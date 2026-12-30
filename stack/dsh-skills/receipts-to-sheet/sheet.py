"""她抄下來的收據 → 核對、算總數、寫成 xlsx。只用標準函式庫，不叫模型、不連外。

用法：python sheet.py 收據.json 成品.xlsx
收據.json：[{"file": "原件路徑", "date": ["第一次抄的", "第二次抄的"], "item": "買什麼", "amount": ["第一次", "第二次"], "currency": "TWD"}]
核對過的定義：原件是文字檔 → 抄的字真的在檔案裡；圖片、PDF → 分兩次各抄一遍，兩次一樣；而且讀得成一個日期、一筆金額。
沒過的寫「未核對」和原因，不進合計。合計用十進位照字面算，分幣別。

規則參考 DSH Go（ccch1mneyyy，AGPL-3.0）的 receipt-content.js（未核對不等於原件沒有、不用浮點數）和
receipt-workbook.js（五個 part 的 xlsx、寫完讀回來逐格比對）。
"""
import argparse
import datetime
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

HEAD = ("日期", "項目", "金額", "幣別", "原件", "備註")
TEXT = (".txt", ".md", ".csv", ".tsv")
MOST_TEXT, MOST_ROWS = 4 * 1024 * 1024, 500
CURRENCY = {"NT$": "TWD", "NTD": "TWD", "TWD": "TWD", "新台幣": "TWD", "新臺幣": "TWD", "台幣": "TWD", "臺幣": "TWD",
            "US$": "USD", "USD": "USD", "美金": "USD", "美元": "USD", "JPY": "JPY", "日幣": "JPY", "日圓": "JPY", "日元": "JPY",
            "EUR": "EUR", "€": "EUR", "歐元": "EUR", "CNY": "CNY", "RMB": "CNY", "人民幣": "CNY", "HKD": "HKD", "HK$": "HKD", "港幣": "HKD",
            "KRW": "KRW", "₩": "KRW", "韓元": "KRW", "GBP": "GBP", "£": "GBP", "英鎊": "GBP"}
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def day(text):
    """一個日期 → YYYY-MM-DD；讀不成一個確定的日子回 None。民國年：寫了民國，或年是三位數。"""
    found = re.fullmatch(r"(民國|中華民國)?\s*(\d{2,4})\s*(?:年|[-/.])\s*(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})\s*日?"
                         r"(?:[\sT(（].*)?", str(text or "").strip())
    if not found:
        return None
    year = int(found[2])
    if found[1] or len(found[2]) == 3:
        year += 1911
    elif len(found[2]) == 2:
        return None      # 26/12/3：分不出哪個是年
    try:
        return datetime.date(year, int(found[3]), int(found[4])).isoformat()
    except ValueError:
        return None


def money(text, currency=""):
    """一筆金額 → (Decimal, 幣別, 幣別是不是另外填的)；讀不成一筆回 None。"""
    text = " ".join(str(text or "").split())
    names = "|".join(sorted(map(re.escape, CURRENCY), key=len, reverse=True))
    found = re.fullmatch(rf"({names}|\$|＄)?\s*(-?\d{{1,3}}(?:,\d{{3}})+|-?\d{{1,12}})(\.\d{{1,2}})?\s*({names}|元|圓)?(?:整|正)?", text, re.I)
    if not found:
        return None
    said = {CURRENCY[mark.upper()] for mark in (found[1], found[4]) if mark and mark.upper() in CURRENCY}
    if len(said) > 1:
        return None
    given = CURRENCY.get(str(currency or "").strip().upper())
    code = next(iter(said), None) or given
    if code is None:
        return None
    return Decimal(found[2].replace(",", "") + (found[3] or "")), code, not said


def _reads(value):
    return [str(each).strip() for each in (value if isinstance(value, list) else [value]) if str(each if each is not None else "").strip()]


def _in_source(words, source):
    """抄的字真的在原文裡，而且沒有截到半個數字（350 不算在 1350 裡）。"""
    return re.search(rf"(?<![\d.,/-]){re.escape(words)}(?![\d/-]|[.,]\d)", source) is not None


def checked(value, source, parse):
    """→ (核對過的值或 None, 沒過的原因)。source：文字原件的全文；None＝圖片或 PDF。"""
    reads = _reads(value)
    if not reads:
        return None, "看不清楚"
    got = [parse(each) for each in reads]
    if None in got:
        return None, f"「{reads[got.index(None)][:30]}」讀不成一個確定的值"
    if any(each[:2] != got[0][:2] for each in got):
        return None, f"兩次看的不一樣（{'／'.join(reads)[:40]}）"
    if source is not None:
        return (got[0], "") if _in_source(reads[0], source) else (None, "原件裡找不到這幾個字")
    return (got[0], "") if len(reads) > 1 else (None, "只看過一次")


def row_of(entry, base):
    """一張收據 → {"date","item","amount","code","file","notes"}；沒核對過的 date／amount 是 None。"""
    path = Path(str(entry.get("file") or ""))
    path = path if path.is_absolute() else base / path
    row, notes = {"file": path.name, "item": (_reads(entry.get("item")) or [""])[0][:200]}, []
    if not entry.get("file") or not path.is_file():
        return {**row, "date": None, "amount": None, "code": "", "why": ["找不到原件"] * 2, "notes": []}
    source = None
    if path.suffix.lower() in TEXT and path.stat().st_size <= MOST_TEXT:
        try:
            source = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            source = None
    date, why_date = checked(entry.get("date"), source, day)
    amount, why_amount = checked(entry.get("amount"), source, lambda text: money(text, entry.get("currency")))
    if amount and amount[2]:
        notes.append("原件沒寫幣別，照她填的")
    return {**row, "date": date, "amount": amount and amount[0], "code": amount[1] if amount else "", "why": [why_date, why_amount], "notes": notes}


def grid(rows):
    """→ 整張表（每格是字或 Decimal）。合計只加核對過的，寫明幾張沒算。"""
    seen, table = {}, [list(HEAD)]
    for number, row in enumerate(rows, 1):
        notes = list(row["notes"])
        same = (row["date"], row["amount"], row["code"], row["item"])
        if row["amount"] is not None and row["date"] and same in seen:
            notes.append(f"和第 {seen[same]} 張的日期、項目、金額一樣，看看是不是重複")
        seen.setdefault(same, number)
        table.append([row["date"] or f"未核對：{row['why'][0]}", row["item"] or "未核對：沒有寫", row["amount"] if row["amount"] is not None
                      else f"未核對：{row['why'][1]}", row["code"], row["file"], "；".join(notes)])
    good = [row for row in rows if row["amount"] is not None]
    left = [str(number) for number, row in enumerate(rows, 1) if row["amount"] is None]
    table.append([""] * len(HEAD))
    for code in dict.fromkeys(row["code"] for row in good):
        mine = [row["amount"] for row in good if row["code"] == code]
        table.append(["合計", f"只算金額核對過的 {len(mine)} 張", sum(mine, Decimal(0)), code, "", ""])
    if left:
        table.append(["沒算進合計", f"{len(left)} 張金額未核對（第 {'、'.join(left)} 張）", "", "", "", ""])
    return table


def _cell(at, value):
    if isinstance(value, Decimal):
        return f'<c r="{at}"><v>{value}</v></c>'
    return f'<c r="{at}" t="inlineStr"><is><t xml:space="preserve">{escape(_plain(value))}</t></is></c>' if value else ""


def _plain(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff\r]", "", str(value))


def write(path, table):
    """寫 xlsx（不蓋掉已經有的檔），再讀回來逐格比對；對不上丟 ValueError。"""
    head, rel = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n', "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    body = "".join(f'<row r="{r}">' + "".join(_cell(f"{'ABCDEF'[c]}{r}", value) for c, value in enumerate(row)) + "</row>"
                   for r, row in enumerate(table, 1))
    cols = "".join(f'<col min="{n}" max="{n}" width="{width}" customWidth="1"/>' for n, width in enumerate((22, 30, 22, 8, 26, 44), 1))
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{NS}" xmlns:r="{rel}"><sheets><sheet name="收據" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{NS}"><cols>{cols}</cols><sheetData>{body}</sheetData></worksheet>',
    }
    with open(path, "xb") as out, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as box:
        for name, text in parts.items():
            box.writestr(name, (head + text).encode("utf-8"))
    want = [[value if isinstance(value, Decimal) else _plain(value) for value in row] for row in table]
    if read(path) != want:
        raise ValueError("寫好的檔讀回來對不上，不要拿去用")


def read(path):
    """把寫好的表讀回來（數字格是 Decimal，空格是空字串）。"""
    with zipfile.ZipFile(path) as box:
        root = ET.fromstring(box.read("xl/worksheets/sheet1.xml"))
    table = []
    for row in root.iter(f"{{{NS}}}row"):
        cells = [""] * len(HEAD)
        for cell in row:
            number = cell.find(f"{{{NS}}}v")
            cells["ABCDEF".index(cell.get("r")[0])] = (Decimal(number.text) if number is not None
                                                       else "".join(node.text or "" for node in cell.iter(f"{{{NS}}}t")))
        table.append(cells)
    return table


def main(argv=None):
    parser = argparse.ArgumentParser(description="收據核對、合計、寫成 xlsx")
    parser.add_argument("entries")
    parser.add_argument("out")
    args = parser.parse_args(argv)
    source = Path(args.entries)
    try:
        entries = json.loads(source.read_text(encoding="utf-8-sig"))
        if not isinstance(entries, list) or not entries or len(entries) > MOST_ROWS or not all(isinstance(each, dict) for each in entries):
            raise ValueError(f"{source.name} 要是一串收據，1 到 {MOST_ROWS} 張")
        if Path(args.out).suffix.lower() != ".xlsx":
            raise ValueError("成品的檔名要是 .xlsx")
        table = grid([row_of(each, source.resolve().parent) for each in entries])
        write(args.out, table)
    except FileExistsError:
        print(f"沒有寫：{Path(args.out).name} 已經有了，換個檔名")
        return 1
    except (ValueError, OSError) as exc:
        print(f"沒有做成：{exc}")
        return 1
    print(f"寫好了：{Path(args.out).name}，讀回來逐格對過。內容：")
    for row in table:
        if any(row):
            print("｜".join(str(value) for value in row))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
