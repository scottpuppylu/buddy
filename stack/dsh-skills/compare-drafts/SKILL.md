---
name: compare-drafts
description: 逐字比兩份稿差在哪。他傳來兩個版本、問哪裡改過時用。
license: AGPL-3.0（規則參考 DSH Go 的 compare-drafts）
---
<!-- 會話開頭只列上面那行 description 和這份檔案的路徑（stack/bridge/xl_skills.py），她要做的時候自己打開這份。
     {PY}、{HERE} 的實際路徑寫在會話開頭那段。 -->
---
【工具】比兩份稿（用 pwsh 跑）
- `& "{PY}" -I -B "{HERE}\compare.py" "舊稿路徑" "新稿路徑"`
- 它逐字比完，印出共幾處、每一處在第幾行、兩邊的原文；［］框起來的是換掉的字。收 txt、md、csv 和 docx（docx 只看段落的字，格式和圖不比）。一次印 40 處，後面的加 `--from 41`。
- 幾處、改成什麼，照它印的。會影響意思的（金額、日期、期限、責任）不要漏。
- 分不出哪份是舊的就看檔名和日期，還是不確定就問他。它說比不了的（PDF、圖片），我照實說這份沒有逐字比過。
