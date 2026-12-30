"""從 OpenCC 的字表產生 line_facts 用的簡→繁折疊對。

資料：同資料夾的 STCharacters.txt（簡→繁）、TSCharacters.txt（繁→簡），取自 BYVoid/OpenCC（Apache-2.0，見 LICENSE）。
規則（只取一個簡體對一個繁體的字）：
1. STCharacters 一行只有一個繁體寫法的才收（「后 → 后 後」這種一對多不收，猜錯會把對的字折壞）。
2. 簡體字本身也是正常繁體字的不收：它出現在 TSCharacters 的左邊（是繁體字），或是別的字的繁體寫法。
3. 手寫的 line_facts._HAND_PAIRS 優先（臺→台、裏→裡這類台灣用語折疊），繁體那邊再照手寫表折一次。
4. 手寫表的目標字（台、裡…）不能再被折成別的字。
5. 繁體那邊照 TWVariants.txt 換成台灣寫法（OpenCC 標準繁體「僞、啓」→ 台灣「偽、啟」；只收一對一的那幾行），
   不然簡體「伪」會折成「僞」，對不上台灣文字裡的「偽」。
輸出 stack/bridge/line_fold_data.py（一個字串，兩個字一組：簡體、繁體）。

用法：python -I -X utf8 stack/third_party/opencc/gen_fold.py
"""
import ast
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.join(HERE, "..", "..", "bridge")
OUT = os.path.join(BRIDGE, "line_fold_data.py")


def read_table(name):
    rows = {}
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        for line in fh:
            if not line.strip() or line.startswith("#"):
                continue
            key, _, values = line.rstrip("\n").partition("\t")
            rows[key] = values.split()
    return rows


def hand_pairs():
    """直接讀 line_zh.py 原始碼裡的 _HAND_PAIRS（不 import，免得產生器依賴整個 bridge）。
    手寫表從 line_facts.py 搬到 line_zh.py（全 bridge 共用的那一份）。"""
    with open(os.path.join(BRIDGE, "line_zh.py"), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_HAND_PAIRS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise SystemExit("line_zh._HAND_PAIRS not found")


def build():
    st, ts = read_table("STCharacters.txt"), read_table("TSCharacters.txt")
    tw = {k: v[0] for k, v in read_table("TWVariants.txt").items() if len(k) == 1 and len(v) == 1}
    hand = dict(hand_pairs())
    hand_targets = set(hand.values())
    trad_forms = set(ts)  # 繁體字（TSCharacters 的左邊）
    for values in st.values():
        trad_forms.update(values)
    pairs = {}
    for simp, values in st.items():
        if len(simp) != 1 or len(values) != 1:
            continue
        trad = values[0]
        if len(trad) != 1 or trad == simp or simp in hand or simp in hand_targets:
            continue
        if simp in trad_forms:
            continue
        trad = tw.get(trad, trad)
        pairs[simp] = hand.get(trad, trad)
    return pairs


# 只給比對用的變體折疊（normalize_zh 的第二層；不給轉繁體用，也不進未成年檢查的字表）。
# 台灣兩種都寫、比對時要當同一個字的（「週末」＝「周末」、「瞭解」＝「了解」），和簡體一對多的字（「后」「发」）。
EXTRA_MERGE = {"姊": "姐"}  # 原本 line_memreuse._VARIANTS 那份


def build_merge(pairs):
    """{字: 代表字}：
    1. STCharacters 一對多那幾行（「发 → 發 髮」「台 → 臺 檯 颱 台」「后 → 後 后」）：簡體字和每個繁體寫法都折成第一個寫法
       （先照 TWVariants、手寫表折一次：「台」那組的代表字是「台」，「吃 → 喫 吃」那組是「吃」）。
       簡體寫法本來就只有一種字（「头发」、「頭髮」都要變成同一串），一對多的字在比對時只能當同一個字。
    2. TWVariants.txt：OpenCC 標準繁體 → 台灣寫法（僞→偽、麪→麵），連同 1. 折完的代表字再折到底。
    3. 手寫表的目標字（台、裡、著…）和已經在一對一表裡的簡體字不動（那兩張表優先）。"""
    st = read_table("STCharacters.txt")
    tw = {k: v[0] for k, v in read_table("TWVariants.txt").items() if len(k) == 1 and len(v) == 1 and len(v[0]) == 1}
    hand = dict(hand_pairs())
    fixed = set(hand.values()) | set(hand) | set(pairs)

    def base(char):
        char = tw.get(char, char)
        return hand.get(char, pairs.get(char, char))

    merge = dict(EXTRA_MERGE)
    for simp, values in st.items():
        if len(simp) != 1 or len(values) < 2 or any(len(v) != 1 for v in values):
            continue
        canon = base(values[0])
        for char in (simp, *values):
            if char != canon and char not in fixed and char not in merge:
                merge[char] = canon
    for variant, taiwan in tw.items():
        for char, target in ((variant, base(taiwan)), (taiwan, None)):
            if char in fixed or char in merge:
                continue
            target = target if target is not None else merge.get(variant, base(variant))
            if target != char:
                merge[char] = target
    for char in list(merge):  # 折到底（A→B、B→C 就直接 A→C），碰到循環就停
        seen, target = {char}, merge[char]
        while target in merge and target not in seen:
            seen.add(target)
            target = merge[target]
        merge[char] = target
    return {k: v for k, v in merge.items() if k != v}


def simp_only(pairs):
    """只會出現在簡體的字（STCharacters 左邊、而且不是任何繁體寫法）：轉繁體的「這段是簡體」判斷用。"""
    st, ts = read_table("STCharacters.txt"), read_table("TSCharacters.txt")
    trad_forms = set(ts)
    for values in st.values():
        trad_forms.update(values)
    return {simp for simp in st if len(simp) == 1 and simp not in trad_forms} | set(pairs)


def _write_chunks(fh, name, body):
    fh.write(f"{name} = (\n")
    for i in range(0, len(body), 80):
        fh.write(f'    "{body[i:i + 80]}"\n')
    fh.write(")\n")


def main():
    pairs = build()
    merge = build_merge(pairs)
    simp = simp_only(pairs)
    body = "".join(a + b for a, b in sorted(pairs.items()))
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write('"""自動產生，不要手改：python -I -X utf8 stack/third_party/opencc/gen_fold.py\n\n'
                 "OpenCC（https://github.com/BYVoid/OpenCC，Apache-2.0）STCharacters.txt 裡一個簡體只對一個繁體的字，\n"
                 '兩個字一組（簡體、繁體）。出處與授權見 stack/third_party/NOTICES.md。"""\n')
        fh.write(f"COUNT = {len(pairs)}\n")
        _write_chunks(fh, "PAIRS", body)
        fh.write("# 只給比對用的變體折疊（兩個字一組：寫法、代表字），見 gen_fold.build_merge\n")
        fh.write(f"MERGE_COUNT = {len(merge)}\n")
        _write_chunks(fh, "MERGE", "".join(a + b for a, b in sorted(merge.items())))
        fh.write("# 只會出現在簡體的字（轉繁體時判斷「這段是簡體」用），見 gen_fold.simp_only\n")
        _write_chunks(fh, "SIMP_ONLY", "".join(sorted(simp)))
    print(f"wrote {OUT} ({len(pairs)} pairs, {len(merge)} merges, {len(simp)} simplified-only)")


if __name__ == "__main__":
    sys.exit(main())
