---
version: alpha
name: 夥伴設定頁（Buddy Panel）
description: >
  夥伴設定頁（/panel）的設計系統。
  token 和元件規則只有這一份。設計目標有三個：圖形化、直覺、簡單，常用的放最前面。
  格式照 google-labs-code/design.md spec（alpha，Apache-2.0）。
  panel_theme.py 讀這段 YAML 產生 CSS；tests/test_design_tokens.py 檢查對比和白名單。
omitted:
  - section: Elevation & Depth
    reason: 併進 Shapes 和 Components（只用一層陰影，見 Shapes）
colors:
  # 不分深淺色的角色（品牌色本身）
  brand-base: "#006C55"
  light:
    bg: "#F4F6F5"            # 頁面底色
    surface: "#FFFFFF"       # 卡片
    surface-2: "#EEF1F0"     # 卡片裡的區塊、分段按鈕的底軌、chip
    ink: "#1D2523"           # 主要文字
    ink-sub: "#5F6B67"       # 說明文字（hint）
    line: "#E1E6E4"          # 只用在分隔線（裝飾用，不需要 3:1）
    line-strong: "#7A8682"   # 輸入框框線、開關關閉時的軌道（非文字元件要 3:1）
    brand: "#006C55"         # 選中、主要按鈕、連結
    on-brand: "#FFFFFF"      # 品牌色上面的字
    brand-soft: "#E3F2EE"    # 選中的淡底、標籤底、「改過」區塊底
    ok: "#178A5C"            # 狀態燈：正常
    warn: "#B7791F"          # 狀態燈：注意
    bad: "#D2463C"           # 狀態燈：壞了
    danger: "#B3261E"        # 刪除、復原這類危險動作的字
    warn-text: "#A84E08"     # 琥珀色警告句（原本的 #B45309 在 surface-2／brand-soft 上不到 4.5，加深一點）
    focus: "#006C55"         # 鍵盤焦點框
    knob: "#FFFFFF"          # 開關裡的圓鈕
  dark:
    bg: "#111615"
    surface: "#1A2120"
    surface-2: "#232B29"
    ink: "#E8EEEC"
    ink-sub: "#9AA8A3"
    line: "#2A3331"
    line-strong: "#6B7A75"
    brand: "#3CC39A"
    on-brand: "#06231B"      # 深色模式選中按鈕的字是深色；白字在 #3CC39A 上只有 2.22:1，不及格
    brand-soft: "#173029"
    ok: "#3CC39A"
    warn: "#E0A93A"
    bad: "#F07167"
    danger: "#F08A93"
    warn-text: "#E0A93A"
    focus: "#7FE0C0"
    knob: "#FFFFFF"
typography:
  # 字型：系統字，不下載網路字型（手機 App 裡、離線都能用）
  title:
    fontFamily: -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif
    fontSize: 20px
    fontWeight: 700
    lineHeight: 1.4
  card-title:
    fontFamily: -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif
    fontSize: 17px
    fontWeight: 600
    lineHeight: 1.4
  body:
    fontFamily: -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif
    fontSize: 16px
    fontWeight: 400
    lineHeight: 1.55
  label:
    fontFamily: -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif
    fontSize: 15px
    fontWeight: 400
    lineHeight: 1.5
  hint:
    fontFamily: -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.5
  meta:
    fontFamily: -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.4
  number-big:
    fontFamily: -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif
    fontSize: 22px
    fontWeight: 700
    lineHeight: 1.2
    fontFeature: '"tnum"'
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 24px
  page-x: 16px
  card-pad: 16px
  row-min: 56px
  hit: 44px
rounded:
  sm: 8px
  md: 12px
  lg: 16px
  full: 999px
motion:
  quick:
    duration: 150ms
    timingFunction: ease-out
  toast:
    duration: 200ms
    timingFunction: ease-out
components:
  page:
    backgroundColor: "{colors.light.bg}"
    textColor: "{colors.light.ink}"
    typography: "{typography.body}"
    width: 560px
  page-wide:
    width: 980px
  card:
    backgroundColor: "{colors.light.surface}"
    rounded: "{rounded.lg}"
    padding: "{spacing.card-pad}"
    shadow: 0 1px 3px rgba(0,0,0,.06)
  scenario-card:
    backgroundColor: "{colors.light.surface}"
    rounded: "{rounded.lg}"
    padding: "{spacing.card-pad}"
  scenario-icon:
    backgroundColor: "{colors.light.brand-soft}"
    rounded: "{rounded.full}"
    size: 40px
  card-title:
    typography: "{typography.card-title}"
    textColor: "{colors.light.ink}"
  row:
    height: "{spacing.row-min}"
    padding: "{spacing.sm}"
  hint:
    typography: "{typography.hint}"
    textColor: "{colors.light.ink-sub}"
  lbl:
    typography: "{typography.label}"
    textColor: "{colors.light.ink}"
  preset:
    backgroundColor: "{colors.light.surface-2}"
    rounded: "{rounded.md}"
    padding: "{spacing.xs}"
    height: 56px
  preset-option-on:
    backgroundColor: "{colors.light.brand}"
    textColor: "{colors.light.on-brand}"
    rounded: "{rounded.sm}"
  seg:
    backgroundColor: "{colors.light.surface-2}"
    rounded: "{rounded.md}"
    padding: "{spacing.xs}"
    height: "{spacing.hit}"
  seg-option:
    textColor: "{colors.light.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
  seg-option-on:
    backgroundColor: "{colors.light.brand}"
    textColor: "{colors.light.on-brand}"
    rounded: "{rounded.sm}"
  switch:
    backgroundColor: "{colors.light.line-strong}"
    rounded: "{rounded.full}"
    width: 52px
    height: 32px
  switch-on:
    backgroundColor: "{colors.light.brand}"
    knobColor: "{colors.light.on-brand}"   # 開著時圓鈕改用 on-brand：深色模式白鈕在亮綠軌道上只有 2.22
  switch-knob:
    backgroundColor: "{colors.light.knob}"
    rounded: "{rounded.full}"
    size: 26px
  stepper:
    backgroundColor: "{colors.light.surface-2}"
    rounded: "{rounded.md}"
    height: "{spacing.hit}"
  input:
    backgroundColor: "{colors.light.surface}"
    textColor: "{colors.light.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: 10px
    height: "{spacing.hit}"
  ta:
    backgroundColor: "{colors.light.surface}"
    textColor: "{colors.light.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: 10px
  btn-primary:
    backgroundColor: "{colors.light.brand}"
    textColor: "{colors.light.on-brand}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    height: "{spacing.hit}"
    padding: 0 16px
  btn-ghost:
    backgroundColor: "{colors.light.surface-2}"
    textColor: "{colors.light.ink}"
    rounded: "{rounded.md}"
    height: "{spacing.hit}"
  btn-danger:
    backgroundColor: "{colors.light.surface-2}"
    textColor: "{colors.light.danger}"
    rounded: "{rounded.md}"
    height: "{spacing.hit}"
  save:
    backgroundColor: "{colors.light.brand}"
    textColor: "{colors.light.on-brand}"
    rounded: "{rounded.md}"
    height: "{spacing.hit}"
  chip:
    backgroundColor: "{colors.light.surface-2}"
    textColor: "{colors.light.ink}"
    typography: "{typography.hint}"
    rounded: "{rounded.full}"
    height: 32px
  tag:
    backgroundColor: "{colors.light.brand-soft}"
    textColor: "{colors.light.brand}"
    typography: "{typography.meta}"
    rounded: "{rounded.sm}"
  changed-dot:
    backgroundColor: "{colors.light.brand}"
    rounded: "{rounded.full}"
    size: 8px
  status-dot:
    rounded: "{rounded.full}"
    size: 12px
  meter:
    backgroundColor: "{colors.light.surface-2}"
    rounded: "{rounded.full}"
    height: 10px
  meter-fill:
    backgroundColor: "{colors.light.brand}"
    rounded: "{rounded.full}"
  day-bar:
    backgroundColor: "{colors.light.surface-2}"
    borderColor: "{colors.light.line-strong}"   # 整條的外框（3:1）；不會找你的時段就是 surface-2 底（不用漸層斜線）
    activeColor: "{colors.light.brand}"   # 會找你的時段；原訂 brand-soft，但它在 surface-2 上只有 1.04:1 看不出來
    rounded: "{rounded.full}"
    height: 16px
  preset-confirm:
    backgroundColor: "{colors.light.brand-soft}"
    rounded: "{rounded.md}"
    padding: "{spacing.md}"
  search:
    backgroundColor: "{colors.light.surface}"
    typography: "{typography.body}"
    rounded: "{rounded.full}"
    height: "{spacing.hit}"
  disclosure:
    textColor: "{colors.light.brand}"
    typography: "{typography.label}"
    height: "{spacing.hit}"
  toast:
    backgroundColor: "{colors.light.ink}"
    textColor: "{colors.light.bg}"
    typography: "{typography.hint}"
    rounded: "{rounded.md}"
    padding: 10px 14px
---

# 夥伴設定頁 DESIGN.md

> 給寫畫面的人和 AI 看。改設定頁的任何畫面之前先讀這份。
> 上面 YAML 的值是標準答案；下面的文字說明為什麼、什麼時候用哪個。
> 設定頁（`line_control_page.py`，含小日記那一頁）的共用 CSS 由 `panel_theme.py` 從上面的 YAML 產生，
> 用 `/*THEME_CSS*/` 佔位嵌進兩頁，不准各寫一份。`tests/test_design_tokens.py` 會自動檢查。

## Overview

一句話：**像手機內建的「設定」App，但每一張卡都先告訴你「她現在怎樣」，再讓你用一個按鍵改。**

- 給誰用：主人一個人，大多在手機上點開（375px 寬），有時在電腦上開（980px 寬）。
- 個性：安靜、溫和、乾淨。主色是一種深綠色（`brand`），其他都是灰階。不花俏、不做漸層大圖。
- 三個目標怎麼落地：
  - **圖形化**：每張情境卡有一個圖示（固定 emoji，見 Components 的圖示表）、一行「現在狀態」、一個圖（量表、24 小時時間條、燈號）。能用圖說的不用一段字說。
  - **直覺**：點了馬上看到結果（樂觀更新＋toast）；預設組按下去，下面立刻寫出「這檔會改什麼」；變灰的項目一定寫原因。
  - **簡單**：第一層只放約 25 個控制（6 張情境卡）；其他收進「細調 ▸」和「🔧 專家」；任何一項都能用搜尋找到。

## Colors

- 只有一個強調色：`brand`。它只用在「選中」「主要按鈕」「連結」「改過的小圓點」「量表填色」。不拿來當裝飾底。
- 灰階分三層：`bg`（頁面）→ `surface`（卡片）→ `surface-2`（卡片裡的區塊、分段按鈕底軌、chip）。不要再多一層。
- 文字只有兩種顏色：`ink`（主要）、`ink-sub`（說明）。不准用 opacity 調淡文字（深色模式會對比不夠）。
- 品牌色上面的字一律用 `on-brand`。**深色模式的 `on-brand` 是深色字**：舊版深色模式選中的按鈕白字在 `#3CC39A` 上只有 2.22:1。
- `line` 只用在分隔線；輸入框框線、開關關閉的軌道用 `line-strong`（非文字元件要 3:1）。
- 狀態燈 `ok／warn／bad` 一定配文字（「正常」「要注意」「壞了」），不能只靠顏色。
- 危險動作（刪除、復原、清空）的字用 `danger`，底用 `surface-2`，不用整塊紅底。
- 提醒、警告句（例如「主動找你目前是關的」）用琥珀色 `warn-text`，不要用紅色，紅色留給危險動作。
- 深色模式：用 `@media (prefers-color-scheme: dark)` 換 `dark` 那組值，並在 `:root` 加 `color-scheme: light dark`，讓下拉選單、時間欄、捲軸也跟著變深色。
- CSS 變數名稱（由 `panel_theme.py` 產生）：
  - 顏色：`--bg --surface --surface-2 --ink --ink-sub --line --line-strong --brand --on-brand --brand-soft --ok --warn --bad --danger --warn-text --focus --knob`
  - 字級：`--fs-title --fs-card-title --fs-body --fs-label --fs-hint --fs-meta --fs-number-big`；字型 `--font`
  - 圓角：`--r-sm --r-md --r-lg --r-full`；間距：`--sp-xs … --sp-xl --hit`；動作：`--dur-quick --dur-toast --ease`；卡片陰影 `--shadow`
  - 舊名（`--card --sub --soft --chip --del`、舊頁 `--warn` 當紅色用）已經全部換掉，不准再用。

對比（WCAG 2.x，`tests/test_design_tokens.py` 每次都重算；下面是目前的值）：

| 組合 | 淺色 | 深色 | 標準 |
|---|---|---|---|
| ink-sub 在 surface-2 上 | 4.88 | 5.87 | 文字 ≥ 4.5 |
| on-brand 在 brand 上 | 6.41 | 7.49 | 文字 ≥ 4.5 |
| danger 在 surface-2 上 | 5.75 | 6.05 | 文字 ≥ 4.5 |
| warn-text 在 brand-soft 上（最差的底） | 4.84 | 6.64 | 文字 ≥ 4.5 |
| line-strong 在 surface 上 | 3.78 | 3.64 | 元件 ≥ 3 |
| warn 燈在 surface 上 | 3.64 | 7.72 | 元件 ≥ 3 |

## Typography

- 字型用系統字：`-apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif`。不載網路字型。
- 字級只准用這 7 個：20（頁標題）／17（卡片標題）／16（內文、輸入框）／15（標籤、按鈕）／13（說明）／12（時間、附註）／22 粗（大數字）。
- **輸入框、textarea、select 的字一律 16px**（共用 CSS 用 `!important` 鎖住）。小於 16px 時 iPhone 點下去會自動放大畫面。
- 粗細只用 400 和 600（大數字和頁標題 700）。
- 數字（錢、次數、token）加 `font-variant-numeric: tabular-nums`，上下對齊比較好比。
- 中文不要用斜體；強調用粗體或 `brand` 色。
- 白名單例外（測試裡有同一張表，要加例外兩邊都要寫理由）：
  - 控制頁首頁頭像 `.face` 的 emoji 44px：它是一張圖（頭像），不是文字。

## Layout

- 手機優先，先畫 375px 再放大。
  - `< 760px`：單欄，內容最寬 560px，左右 16px。
  - `≥ 760px`：情境卡改兩欄 grid，內容最寬 980px。
- 間距只用 4 的倍數：4／8／12／16／24。卡片之間 12，卡片內距 16，列和列之間是分隔線加 8 上下距。
- 頁面骨架（由上到下）：
  1. 固定在上方的標題列：頁名＋搜尋框（🔍）。
  2. 「她現在」摘要條（一行：心情・在不在電腦前・本月花費）。
  3. 6 張情境卡（第一層）。
  4. 四個獨立頁的入口。
- 一列（row）：左邊標題＋說明，右邊控制項；最小高度 56px。控制項是分段按鈕且超過 3 個選項時，在手機上換到標題下面整行顯示。
- 安全區：底部 toast 和固定按鈕要加 `env(safe-area-inset-bottom)`（toast 已加）。
- 鍵盤打開時，正在編輯的欄位和它的「儲存」按鈕要捲到可見範圍（`scrollIntoView({block:"center"})`）。

## Shapes

- 圓角四級：8（分段按鈕裡的選項、標籤）／12（輸入框、按鈕、卡片裡的區塊）／16（卡片）／全圓 999（開關、chip、搜尋框、分頁按鈕、圓點、頭像）。不用 50%。
- 卡片：`surface` 底＋1px `line` 框＋淺色模式一層很淡的陰影（`components.card.shadow`）；深色模式不用陰影。
- 只有三個東西可以浮起來：固定標題列、toast、確認對話框。

## Motion & Micro-interaction

- 所有過場 150ms ease-out：開關滑動、選中變色、展開「細調」。
- toast 200ms 淡入，停 3.2 秒。
- 有 `prefers-reduced-motion: reduce` 時，全部過場改成 0（共用 CSS 已處理）。
- 按下去的回饋（直覺的核心）：
  - 開關、分段按鈕、預設組：**按下立刻變**，同時送出；失敗就變回去並跳紅色 toast。
  - 送出中的那張卡加 `.busy`（半透明、不能再點），不超過 1 秒就不要加轉圈圈。
  - 文字欄位：改了之後「儲存」才變成可按（主要按鈕色），旁邊出現「未儲存」標籤；存好跳「已儲存」toast。

## Voice & Content Strategy

- 白話、台灣用語，跟 `settings_doc_rows.py` 開頭的寫法規則一致：
  - 標題講「她會怎樣」：「她多常找你」，不是「主動訊息頻率」。
  - 說明講「打開／調高會怎樣」，一兩句。
  - 第一層和第二層不出現程式名詞（token、半衰期、EMA、op 名稱）。專家層可以有，但要附白話。
- 數字一定帶單位：「40 分鐘」「一天 2 則」「$12／$20」。
- 預設組的選項名稱用生活語言＋emoji：「🌙 安靜一點」「☀️ 平常」「💬 多找我」。
- 選了預設組後，下面固定一行寫出這一檔的實際內容，例如「平常：大約 40 分鐘一次、8 點到 24 點」。
- 變灰時寫原因：「要先打開『閒聊拆成幾個泡泡』」。
- 危險動作的確認句要說清楚後果和能不能復原：「刪掉這筆記憶？可以在『最近的記憶變更』還原。」
- 錯誤訊息講下一步：「格式不對：請寫 0～24 的整數」。

## Components

元件名稱對應現有程式（`h()` 組畫面的函式）。改版時延用名稱，只換樣式。控制頁在 `line_control_page.py`，樣式由 `panel_theme.py` 從 YAML 產生；標「已做好」的是後來加、已經在頁面上的，標「新增」的是還沒做的。

| 元件 | 現有函式／class | 用在哪 | 規則 |
|---|---|---|---|
| 情境卡 scenario-card | `scene()` → `.card.scene`（已做好） | 首頁第一層 6 張 | 結構固定：圖示（`.scene-ic` 40px 圓底 emoji）＋標題＋一行現在狀態＋圖（時間條／量表）＋預設組或 1～4 個控制＋「細調 ▸（這類共 N 項，在「某頁」）・改過 M 項」；卡片只放 `panel_presets.SCENES` 列的既有鍵，不新增鍵 |
| 預設組 preset | `preset()`（已做好）；後端 `preset_apply`（`panel_presets.py`） | 「她多常找你」「她怎麼說話」 | 3 檔，高 56px，emoji 在字上面；選中用 `brand` 底＋`on-brand` 字＋✓（`aria-pressed`）；下面一行寫出這一檔的實際內容（由值產生）；值被細調改過時顯示「目前是自訂」並保留三檔可按。按了先出確認區 `.confirm`（`preset-confirm`：列出「名稱：舊 → 新」＋套用／取消），套用後出「↩ 復原」一鍵改回原值。後端逐項走原本的動作，只收白名單鍵、最多 8 項 |
| 分段按鈕 seg | `seg()` | 3～5 個互斥選項 | 整組高 44px；超過 5 個改 select；選項文字不換行，太長就換到下一行顯示整組；超過 20 字的選項自己一行、可以換行（`.long`，手機寬度才不會超出卡片） |
| 開關 sw | `sw()` | 立刻生效的二選一 | 52×32，關的軌道 `line-strong`、開的軌道 `brand`、關時圓鈕 `knob`、開時圓鈕 `on-brand`（深色模式白鈕在亮綠上只有 2.22，改深綠鈕 7.49）；`aria-pressed` 要對；有危險後果的要 `ask`；樣式只在共用 CSS |
| 步進器 stepper | `step()`（已做好） | 小範圍整數（時段 0～24 點、花費上限） | 「－ 3 ＋」，兩個按鈕各 44px；長按不連發；到邊界變灰（`disabled`）；數字用 `<output>`＋等寬數字。花費上限固定步距：$50 以上 ±$10，以下 ±$1，要精確數字到細調輸入 |
| 滑桿 slider | 新增 `slide()` | 專家層的 0.x 小數 | 一定搭配數字顯示和「↺ 預設」；不用在第一層 |
| 一列 row | `row()` | 細調和專家 | 標題（16）＋說明（13，`ink-sub`）＋右側控制；改過的話標題前有 `changed-dot` |
| 標籤 lbl | `lbl()` | 輸入框上面的名稱 | 15px；括號裡的範圍用 `hint` 樣式 |
| 說明 hint | `hint()` | 任何補充說明 | 13px `ink-sub`；一段最多兩句；更長的放進「說明 ▸」 |
| 警告句 warn-text | `.warn-text` | 「主動找你目前是關的」這類提醒 | `warn-text` 琥珀色、700 粗；前面加 ⚠ |
| 文字框 ta | `ta()` | 多行文字設定 | 16px 字；下方右邊顯示「字數／上限」；有草稿（`DR`）時顯示「未儲存」 |
| 儲存 save | `save()` | 文字和數字欄位 | 主要按鈕；沒改過時是 ghost 樣式且不能按；同一列可放「↺ 預設」ghost 小按鈕 |
| 按鈕 btn | `btn()` | 動作（立刻備份、預覽） | primary／ghost／danger 三種；全部 44px 高；`small` 在觸控裝置上也補到 44px |
| 比較條 stat | `stat()`、`stats()` → `.stat`；短的一排用 `.bar` | 用量對上限、幾個數字比大小（每月估計、記憶條數、花在哪） | 左邊名稱、右邊數字、下面一條 `meter`；`stat()` 的條是佔上限的比例，`stats()` 是跟這一組最大的比；數字一定寫出來，條只是輔助（`aria-hidden`） |
| 大數字 nums | `nums()` → `.money .n` | 「今天幾次」「這個月多少錢」這種單一數字 | 22px 數字＋一行小字說是什麼；沒有上限可比時才用，有上限的用 stat |
| 一排標籤 tags | `tags()` → `.tags .tag` | 附帶的小資訊（版本、幾條、預設值） | 只看不能點；一個標籤一件事 |
| 說明 note | `note()` → `more("說明：…")` | 超過兩句的說明 | 原文收進展開區，標題寫是哪件事的說明 |
| 量表 meter | `.meter` | 花費、記憶量、心情 | 單色 `brand` 填色（不用漸層）；一定配數字文字（「$12／$20」），不能只有條 |
| 24 小時時間條 day-bar | `dayBar()` → `.dbar`（已做好） | 「她多常找你」「她自己的生活」 | 0～24 點橫條（24 格，不用行內樣式），會找你的時段塗 `brand`、其他時段留 `surface-2` 底、整條 `line-strong` 外框（原訂勿擾斜線要用漸層，和「不准漸層背景」衝突，改成空格＋外框）；下面一行 0／6／12／18／24 刻度；一定配文字（「8 點～24 點會找你」）。原訂 `brand-soft`，但它在 `surface-2` 上只有 1.04:1，改 `brand` |
| 狀態燈 | `lights()` → `.light` `.dot` | 首頁「各部分正常嗎」、備份、登入、連線 | 圓點＋文字；不只靠顏色；沒在用的燈 `.off` 用 `line-strong` |
| 改過的記號 | `.changed-dot`（已做好） | 第一層跟預設不一樣的設定 | 8px `brand` 圓點（`aria-label=改過`）；卡片摘要寫「改過 M 項」；旁邊有「↺ 預設」ghost 小按鈕，按了送說明表的預設值。預設值隨模型清單變的鍵（`DYNAMIC`）不標 |
| 展開 disclosure | `more()` | 細調 ▸、🔧 專家、說明 ▸ | summary 至少 44px 高；寫出裡面有幾項、改過幾項；展開狀態記在 `OP` |
| 搜尋 search | 頁首 🔍 → `#sbox`、`drawSearch()`（已做好） | 頁首 | 同時搜設定名稱和白話說明（說明表 `SETTINGS_DOC`）、卡片標題、展開區標題、情境卡；結果顯示路徑「💬 聊天 › 主動找你」＋一行說明，點了切頁、展開、捲到那個控制並閃一下 |
| 變灰 disabled | `.faded` | 條件不成立的設定 | 透明度 .55＋寫原因；永遠用不到的才藏 |
| toast | `#toast` | 每次操作結果 | `role="status"` `aria-live="polite"`；底部加安全區；樣式只在共用 CSS |
| chip／tag | `.chip` `.tag` | 快選詞、記憶分類 | chip 可點（32px 高，手機上整列間距補到 44px）；tag 不可點 |

情境卡圖示表（固定，不要每次換）：

| 卡 | 圖示 | 卡 | 圖示 |
|---|---|---|---|
| 她多常找你 | 💬 | 花多少錢 | 💰 |
| 她怎麼說話 | 💁 | 電腦和桌寵 | 🖥 |
| 她記多少 | 🧠 | 做事和工具 | 🛠 |
| 她自己的生活 | 🌱 | | |
| 提醒和通知 | ⏰ | Discord | 🎮（不用 💬，避免和「她多常找你」撞） |
| 系統 | ⚙️ | 搜尋 | 🔍 |

（emoji 是唯一的圖示來源：不載 icon font、不放外部圖片。一張卡標題只放一個 emoji。）

## Do's and Don'ts

（互動和無障礙的規則改寫自 Vercel Web Interface Guidelines，MIT，見 `stack/third_party/NOTICES.md`。）

Do：

- 用 token（CSS 變數）寫顏色、字級、間距、圓角。新加的值先加進本檔再用。
- 每一個可以按的東西至少 44×44px（手機）。
- 每一個控制項都有看得見的名稱，或 `aria-label`。
- 用 `:focus-visible` 畫焦點框（2px `focus` 色、外移 2px）；共用 CSS 已處理，不要在單頁把 `outline` 關掉。
- 開關、分段按鈕按了立刻變，失敗再變回去。
- 操作結果用 toast 講，toast 要 `role="status"` `aria-live="polite"`。
- 預設組旁邊寫出這一檔的實際內容。
- 變灰一定寫原因。
- 同一個設定出現在兩個地方時，寫「和『…』是同一個」。
- 下載檔案同時給「複製到剪貼簿」，因為聊天軟體內建瀏覽器的下載不可靠。
- 改完畫面在 375px 淺色、375px 深色、1280px 淺色各看一次。

Don't：

- 不准在頁面裡寫死色碼（`#xxxxxx`、`rgb()`）；只准 `var(--…)`。色碼只能出現在本檔的 YAML。
- 不准新增 `style="..."` 行內樣式排版（舊頁還留著一些 `style="margin-top:0"`，之後改成 class）。
- 不准在品牌色上放白字（深色模式會不及格），一律用 `on-brand`。
- 不准用 opacity 調淡文字來當說明文字。
- 不准在第一層放裸數字欄（要打字的數字）；改成預設組、步進器或分段按鈕。
- 不准用 `innerHTML` 放使用者資料（沿用控制頁 `h()` 的做法）。
- 不准加第二個強調色、漸層背景、大陰影、動畫插圖。
- 不准用 emoji 當唯一的意思表達（emoji 後面一定有文字）。
- 不准依賴 `<a download>`、Service Worker、網路字型、外部 CDN。

## Responsive Behavior

（awesome-design-md 格式的擴充段，MIT；google spec 會當成未知段保留。）

| 寬度 | 版面 |
|---|---|
| 320～379px | 單欄；分段按鈕超過 3 項時換到標題下方整行；預設組 3 檔仍一行（字縮成只有 emoji＋兩字） |
| 380～759px | 單欄，最寬 560px |
| ≥ 760px | 情境卡兩欄；細調展開時那張卡跨兩欄（`.span`） |

## 這段先不要記（standby）

設定頁最上面和電腦聊天頁各有一顆，程式在 `pause_notes.py`，放在 `app.STANDBY["store"]`；其他檔講到 standby 都是問它。電腦借別人聊一下、測試、今天只想隨口講講的時候用。

- 開著：她照常回話，這段不進封存、記憶、日記，也不看螢幕、不主動說，桌寵睡著，桌面小工具空白。整塊換底色加框、按鈕變「關掉，照常記」、寫從什麼時候開始；不能只靠顏色。
- 關掉：聊天頁上那段清掉；那段不當成漏掉的補記；她換一段新的對話，只知道從幾點到幾點開著過。開關存在資料庫，重開程式照舊。
- 會留下的寫在按鈕旁邊（`pause_notes.ABOUT`，120 字內）。改了會留什麼，同一個 commit 改那一句。

## Agent Prompt Guide

（awesome-design-md 格式的擴充段，MIT。改畫面時給 AI 助手看的提示。）

- 「照 `stack/bridge/DESIGN.md` 改；只用裡面的 token 和元件；要加新元件，先在 DESIGN.md 的 Components 表加一列（YAML `components` 也加），再寫程式。」
- 「兩頁共用同一段 CSS（`panel_theme.py` 從本檔 YAML 產生，嵌在 `/*THEME_CSS*/`），不准在單一頁加只屬於它的顏色或字級。」
- 「改完跑 `python -X utf8 -m unittest tests.test_design_tokens`（在 `stack/bridge`）；交件附三張截圖：375 淺色、375 深色、1280 淺色。」
