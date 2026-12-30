# 夥伴 App 和電腦之間的格式（第 1 版）

版本永遠是 `v:1`。之後**只加欄位和種類，不改意思、不刪欄位**。看不懂的欄位、按鈕、`type`、`room` 一律略過，不報錯。
手機每次 `events` 帶 `can`（我會處理什麼），電腦在 `status` 回 `caps`（我有什麼）；兩邊各自更新都還能聊。
標「第 2 批」「第 3 批」「第 4 批」的格式已經定好，正式的電腦還沒做完之前 `caps` 裡會沒有它；這時叫了會回 404 或 `unsupported`。第 2、3、4 批的全部可以先用假伺服器試。

電腦端實作：`app_crypto.py`、`app_gateway.py`。測試向量：`tests/app1_vectors.json`。假伺服器：`tests/app1_fake_server.py`。

## 用了什麼現成的
| 部分 | 標準 | 電腦端 | 手機端 |
|---|---|---|---|
| 加密信封 | JWE（RFC 7516）compact，`alg=dir`、`enc=A256GCM` | jwcrypto 1.6.4 | `com.nimbusds:nimbus-jose-jwt` 10.11.1（Apache-2.0）。也可只用 Android 內建 `AES/GCM/NoPadding`，見下 |
| 包的用途分開 | `typ`（RFC 8725） | — | — |
| 補收 | Matrix `/sync`：帶上次的位置，沒新東西就等，回應給下一個位置 | — | — |
| 「收到」 | 另外一支 `ack`，收到並存好才叫 | — | — |
| 配對連結 | DSH Go `pair_link.dart` | — | 同一支檔案改名就能用 |

## 信封
每個請求和回應的 HTTP body 就是一串 JWE compact（`表頭..亂數.密文.檢查碼`，第二段是空的），`Content-Type: application/jose`。全部是 `POST`。

表頭剛好六個欄位，全是字串，多或少都會被拒：

| 欄位 | 值 |
|---|---|
| `alg`、`enc` | `dir`、`A256GCM` |
| `kid` | 配對時 `pair.` ＋ QR 的 `s`；其他時候是 `device_id` |
| `typ` | `xl1+req` 請求、`xl1+res` 回應、`xl1+addr` 換網址 |
| `htu` | 路徑，例如 `/app/v1/messages`；換網址用 `addr` |
| `jti` | 請求時手機產生的 UUID，每次新的；回應帶回同一個 |

不可以壓縮（沒有 `zip`）。手機收到回應要檢查：`typ` 是 `xl1+res`，`htu`、`jti`、`kid` 和自己送的一樣。不一樣就當這次連線失敗，重試。

不用 nimbus 的話：金鑰 32 位元組；亂數是第三段 base64url 解開（12 位元組）；AAD 是第一段**那串字本身**的 ASCII 位元組；Android 的密文要把第四段和第五段（16 位元組）解開後接在一起。

## 配對
QR 和連結是同一串：`buddy://pair?v=1&k=<配對金鑰>&s=<一次性代碼>&n=<名稱>&a=<網址,網址>`
- `k` 是 32 位元組的 base64url（不補 `=`，標準寫法）。只用來配對。
- 5 分鐘內有效，只給一支手機。

`POST <網址>/app/v1/pair`，用 `k` 加密，`kid`＝`pair.<s>`：
- 送 `{"install":"<手機第一次開時產生的 UUID，留著>","device":"Pixel 8"}`
- 回（也用 `k` 加密，`kid` 同上）`{"device_id":"d.…","key":"<長期金鑰 base64url>","box":"…","last_seq":120}`
- 之後全部用 `key`。`k` 丟掉。沒收到回應就用同一個 `install` 重送，會拿到同一個結果。

## API（解開後的內容）
成功一律 HTTP 200。

| 路徑 | 送 | 回 |
|---|---|---|
| `messages` | `{"id":"UUID","text":"…","quote":null,"files":[],"sent_at":…}` | `{"ok":true,"duplicate":false,"seq":121}` |
| `events` | `{"box":"…","after":120,"wait":25,"typing":false,"addr_n":3}` | `{"box":"…","items":[…],"more":false,"last_seq":123,"typing":false,"addr":null}` |
| `ack` | `{"box":"…","upto":123,"read":122}` | `{"ok":true}` |
| `approve` | `{"seq":123,"token":"授權碼"}` | `{"ok":true}` 或 `{"ok":false,"why":"expired"}` |
| `status` | `{}` | `{"brain":"ok","queue":0,"version":"…"}` |

- `messages` 失敗：`{"ok":false,"why":"…","say":"給人看的一句話"}`。`why`：`too_long`（超過 2 萬字，重送沒用）、`bad_request`、`busy`（等一下用**同一個 `id`** 重送）；帶 `files` 時另有 `not_found`、`too_big`、`unsupported`（見「檔案」）。`seq` 是他這句在收件匣的號碼；格式允許 `null`（沒有存進收件匣），現在的電腦不會回，手機遇到時當作已送出、沒有號碼。
- standby 開著時（「這段先不要記」，他在設定頁或電腦的聊天頁打開），聊天照常收、照常回。
- `quote`：他引用的那一則，`{"key":"那一則的 key"}` 或 `null`。電腦用 `key` 從收件匣查原文，手機送來的原文不看。查不到就告訴她「抓不到是哪一句」，這句話照收。
- `files`（第 3 批）：先傳好的檔的編號，字串陣列，例 `["f_u…","f_u…"]`，最多 8 個，沒有就 `[]`。有檔案時 `text` 可以是空的。`caps` 沒有 `upload` 的電腦不要帶。`sent_at` 只當紀錄，電腦不檢查。
- `expires_at`（選填，秒）：超過這個時間就別做。離線時先收著的話，連上才送到、已經過了，電腦回 `why:"expired"`，不交給她；手機標「過時，沒送」，不再自動重送。沒過就照收，她也會知道這個時間。

### 第二階段加的介面

| 路徑 | 送 | 回 |
|---|---|---|
| `action` | `{"id":"UUID","token":"…","value":"…"}` | `{"ok":true,"say":"…"}`，結果走 `events` |
| `react` | `{"id":"UUID","key":"那一則的 key","emoji":"👍","on":true}` | `{"ok":true}` |
| `view_get` | `{"name":"console"}` | `{"ok":true,"key":"view:console","card":{…}}` |
| `blob_get` | `{"id":"f_…","part":0}` | `{"ok":true,"id":"f_…","part":0,"parts":40,"size":…,"sha256":"…","data":"base64"}` |
| `touch` | `{"id":"UUID","part":"head","kind":"pat","n":1,"what":"","at":…}` | `{"ok":true,"say":""}` |
| `facts` | `{"id":"UUID","items":[{"kind":"app_open","at":…}]}` | `{"ok":true}` |
| `blob_begin`、`blob_put`、`blob_end`（第 3 批） | 見「檔案」 | |
| `history`、`search`（第 2 批） | 見「歷史和搜尋」 | |
| `panel_page`、`panel_state`、`panel_status`、`panel_act`、`panel_diary`、`panel_pet_chats`（第 2 批） | 見「設定頁」 | |
| `bond`、`calendar`（第 2 批） | 見「我們的事和月曆」 | |
| `moves`、`openers`、`widget`（第 4 批） | 見「房間」 | |
| `work`、`work_act`（第 5 批） | 見「交代的事」 | |
| `postcards`、`postcard_act`（第 5 批） | 見「明信片」 | |

- 會改東西的那幾支都帶 `id`，是手機產生的 UUID，**重送用同一個**：電腦只做一次，回一樣的結果。
- 失敗一律 `{"ok":false,"why":"代號","say":"給人看的一句話"}`。`why` 只有：`too_long`、`bad_request`、`busy`（等一下用同一個 `id` 重送）、`expired`、`used`、`standby`、`too_big`、`not_found`、`unsupported`，和上傳才有的 `missing`、`bad_sum`。手機直接顯示 `say`，不要自己編。（舊的 `ack` 另有 `box`。）

**`action`**：按任何按鈕。`token` 是那顆按鈕帶的；`value` 只有 `input`（他打的字）和 `select`（選的那個 `value`）要帶。
- `approve` 那顆**不走這裡**，照舊走 `approve`。
- `say`、`choice`：等於他自己打了那句。電腦會把那句存成 `role:"me"`、`key:"self:<id>"` 從 `events` 送來，手機不用自己先畫；要先畫就用這個 `key` 去重。這不算同意動電腦。
- 其他的：馬上回 `ok:true` 表示收到。做完從 `events` 來一筆 `card_update`（換成新的卡）或 `action_done`（一句結果），兩種的 `ref` 都是按鈕所在那一則或那張卡的 `key`。
- 交辦工作、深度研究的 `input`：他打的字也照 `say` 那樣存成 `role:"me"`、`key:"self:<id>"`，聊天裡看得到他問了什麼。其他輸入框（記住、搜尋、提醒…）不存。
- 每顆只能按一次。過期回 `expired`，按過了回 `used`；同一個 `id` 重送不算第二次。同一張卡的其他按鈕不受影響。
- 按鈕帶 `"again":true` 的可以一直按（見「按鈕」）：**每按一次換一個新的 `id`**，就是新的一次；同一個 `id` 重送還是只算一次。過期照樣回 `expired`。
- 按下去、還沒等到結果前，手機把那顆變灰就好；等不到（30 秒）恢復可按，再按用同一個 `id`。

**`react`**：在哪一則上按或收回（`on:false`）表情。`emoji` 是一個 emoji 字元。按在她的話上，她下一次就會知道。

**`view_get`**：拿一張卡。`name` 只能是 `status` 的 `views` 列出來的，每一個有 `name` 和 `label`，手機照 `label` 顯示。目前：
`console` 控制台、`menu` 全部功能、`status` 她的狀態、`remind` 提醒、`alert` 到價、`morning` 早報、`notify` 主動通知、`voice` 她的聲音、`memory` 記憶、`models` 模型、`work` 工作模式、`deep` 深度研究、`computer` 電腦和桌寵。
這種卡不存進收件匣，`key` 是 `view:<name>`；`card_update`、`action_done` 的 `ref` 會是它。那個畫面沒開著就略過。電腦做卡要一點時間，HTTP 逾時設 30 秒。

**`touch`**：他摸她、餵她。`part`：`head`、`face`、`body`、`leg`、`tail`、`hug`。`kind`：`tap` 戳、`pat` 摸、`tease` 逗、`hug` 抱、`shake` 搖、`feed` 餵（第 4 批，`caps` 有 `feed` 才送），沒帶或看不懂都當 `tap`。`n` 是這一下連續幾次（1～99）。`what` 只有 `feed` 用。回的 `say` 見「房間」。

**`facts`**：手機給她知道的事實。`kind`：`app_open`（打開 App）、`app_stay`（還在 App 裡，第 4 批，見「房間」）、`quiet`（現在別吵我，第 5 批，見「現在別吵我」）。只放進她的脈絡，她不會因此馬上講話。不認得的 `kind` 略過、照樣回 `ok`。通知和用了哪個 App 見「手機上的事」。不要送位置。
- 解鎖沒過也走這裡：`{"kind":"guard","what":"unlock","why":"cancel","at":…}`。`why`：`cancel`（他取消）、`lockout`（試太多次被手機鎖住）、`error`（其他）。電腦只記一筆紀錄：不告訴她、不回話、不影響下一次。不帶指紋、臉的任何資料，也不帶是為了按哪一顆。沒過的那次就不要送 `approve`。`caps` 有 `facts_guard` 才會記；沒有的電腦會略過、照樣回 `ok`，所以送了不用管。

### status
```json
{"brain":"ok","queue":0,"version":"abc1234",
 "caps":["action","react","view_get","quote","edit","card","presence","system","daily","expires_at","touch","facts","blob_get","update","again","facts_guard","play","acts",
         "upload","files","voice","link_preview","map","history","search","panel","bond","calendar",
         "feed","face","stay","act","steps","moves","openers","widget",
         "helpers","quiet","work","postcards"],
 "views":[{"name":"console","label":"控制台"}],
 "her":{"state":"idle","mood":"開心","doing":"在滑脆","face":"happy"},
 "app":{"version":"0.2.0","code":3,"size":21843210,"sha256":"…","file":"f_…"}}
```
- `caps`：沒有這一欄就是舊電腦，只用第一階段的功能。第 2 批的字：`history`、`search`、`panel`（六支 `panel_*` 全部能用才有）、`bond`、`calendar`、`again`、`facts_guard`。第 3 批的字：`upload`（可以傳檔給她）、`files`（她會送檔案和圖）、`voice`（她會送語音）、`link_preview`（會補網址卡）、`map`（她會附地圖）。第 4 批的字：`feed`（可以餵她）、`face`（`her` 有 `face`）、`stay`（收 `app_stay`）、`act`（她回話會帶動作）、`steps`（做事那一則會帶步驟）、`moves`、`openers`、`widget`（那支介面能用）。第 5 批的字：`work`（交代的事）、`helpers`（進行中的那件會帶每個幫手做到哪）、`postcards`（明信片）、`quiet`（收「現在別吵我」）。沒有哪個字，手機就不要放那個入口。
- `her`：`state` 是 `idle`、`thinking`、`working`、`asleep`、`out`，不認得當 `idle`。`mood`、`doing` 可能是空字串，空的就不顯示。`face` 見「房間」。
- `app`：電腦上最新的安裝檔，沒有就是 `null`。`code`（Android 的 versionCode）比手機自己的大才提示更新。下載用 `blob_get`，見「檔案」。

### events
1. 第一次用配對回的 `box` 和 `last_seq`。之後每次把回應的 `box`、`last_seq` 原樣帶回（就是 Matrix 的 `next_batch`）。
2. 有新東西立刻回；沒有就最多等 `wait` 秒（上限 25）回空的 `items`。收到就馬上再問。HTTP 逾時請設 40 秒。
3. `more` 是 `true` 代表還有，直接再問，不用等。一次最多 50 則。
4. `box` 換了（電腦的收件匣重建過）：直接改用回應的 `box` 和 `last_seq`，已經存的照 `key` 去重。
5. `typing`、`addr_n` 帶手機現在知道的值；不一樣時電腦會提早回，不用等滿。不帶也可以。
6. `addr` 不是 `null` 時是 `{"url":"https://…","n":4}`：`n` 比手機記的大就存起來改用新網址，下一次就打新的。電腦只會給 `https`；不是的不送（只有假伺服器用本機 `http`）。
7. `can`（選填）：手機會處理的種類，一個字串陣列，每次都帶。沒帶就是舊手機：電腦只送一般訊息、`approve` 按鈕、卡片只送字。可以放的字：
   - 事件：`edit`、`retract`、`react`、`card_update`、`action_done`、`presence`、`read`
   - 房間：`system`、`daily`
   - 內容：`card`、`quote`、`md`、`image`、`file`、`voice`、`chart`、`link_card`、`map`、`act`（房間的動作，第 4 批）
   - 按鈕：`say`、`choice`、`command`、`feedback`、`input`、`select`、`link`、`open`
   - `page`：開得了 App 自己的畫面（`open` 的 `view` 是 `page:…`，見「按鈕」）。沒說的手機，電腦不放這種按鈕
8. `guard`（選填）：手機自己擋下了幾次。`{"id":"<UUID>","counts":{"bad_response":2,"bad_pair_link":0,"bad_addr_link":1,"bad_item":3},"last_at":1797600000}`。
   - 只有這四種：回應解不開或缺欄位、配對連結不能用、換網址連結不能用或過期、收到的一則格式不對被跳過。次數 0～100000。不帶內容、不帶網址。
   - 電腦照 `id` 去重記進 `guard_events`，回應多一欄 `"guard_ok":"<同一個 id>"`。第一次收到的那次馬上回，不等滿 `wait`。
   - 手機收到同一個 `id` 才把那一批刪掉；沒收到就下次帶同一個 `id` 再送。之後新增的次數算下一批。
   - 沒帶、格式不對、不認得的種類都不影響收訊息：壞的那一項略過，`id` 不是 UUID 就整個不理、也沒有 `guard_ok`。舊電腦不會回 `guard_ok`，手機留著就好。

`items` 一筆：
```json
{"seq":123,"key":"唯一鍵","role":"her","kind":"reply","request_id":"xlh-app-…","text":"剛剛看到一隻很胖的貓",
 "part":0,"total":2,"actions":[{"type":"approve","label":"✅ 照這樣做","token":"…"}],"files":[],"at":1797600000}
```
- `kind`：`reply`、`proactive`（她主動傳的）、`notice`（系統通知）、`self`（他在 App 傳的，`role` 是 `me`，`key` 是 `self:<id>`）。
- 上面沒寫的欄位見下一節。沒有那一欄就當預設值。
- **用 `key` 去重**，不要用 `seq`。`self` 那筆的 `key` 對得上自己剛送的，畫面上不要多一則。

### 每一筆的完整欄位
```json
{"seq":812,"key":"…","type":"message","role":"her","kind":"reply","room":"chat","from":"app",
 "request_id":"…","text":"給舊手機看的字","format":"plain","part":2,"total":3,"at":1798142400,
 "quote":{"key":"…","role":"me","text":"最多 300 字"},"files":[],"actions":[],"card":null,"ref":null,"map":null,"act":null,"extra":{}}
```
| 欄位 | 內容 |
|---|---|
| `type` | `message`（預設）、`edit`、`retract`、`react`、`card_update`、`action_done`、`presence`、`read` |
| `room` | `chat`（預設）、`system`（系統通知）、`daily`（她的日常貼文） |
| `from` | 這句在哪裡說的：`app`（預設）、`discord`、`pet` |
| `format` | `plain`（預設）或 `md` |
| `quote` | 引用了哪一則：`key`、`role`（`me`／`her`）、`text`。沒有就是 `null` |
| `ref` | `edit`、`retract`、`react`、`card_update`、`action_done` 指的那一則的 `key`，或 `view:<name>` |
| `files` | 這一則帶的檔，見「檔案」。可能有字也可能沒字 |
| `map` | 她附的地點，見「地圖」。沒有就是 `null` |
| `act` | 她說這句時做的動作 `{"id","name"}`，見「房間」。沒有就是 `null`（第 4 批） |
| `extra` | 之後加東西的地方。手機資料庫存整包。`extra.steps`：她這次做事的步驟，見「房間」（第 4 批） |

`type` 不是 `message` 的**不另外存成泡泡**，只更新 `ref` 指的那一則；手機上沒有那一則就略過。`text`、`files`、`card` 都空的也不存成泡泡。每一種都照樣算進 `seq`，要 `ack`。

| `type` | 做什麼 |
|---|---|
| `edit` | 那一則整個換成這一筆的 `text`、`format`、`card`、`actions`、`files`、`map`。例：先來「我想一下…」，答案好了用這一筆改掉。`kind`、`part`、`total` 也用這一筆的。之後 `quote`、`react` 用原本那則的 `key`，`approve` 用這一筆的 `seq` |
| `retract` | 收掉那一則 |
| `react` | `extra`：`{"emoji":"👍","on":true}`。`role` 是誰按的。`on:false` 是收回。同一個人在同一則可以按好幾種 |
| `card_update` | 那一則或那張 `view:` 的 `card` 換成這一筆的。`card` 有 `"kind":"link"` 的是網址卡，補在字下面，字要留著（見「網址卡」） |
| `action_done` | 一顆按鈕做完了。`extra`：`{"id":"按的時候的 id","state":"done"}`，`text` 是一句結果，顯示在那一則或那張卡下面。可能又帶 `actions`（例：按 👎 之後問哪裡不好），也顯示在下面 |
| `presence` | 她在做什麼變了。`extra` 和 `status` 的 `her` 一樣，`text` 是顯示用的一句（通知列、標題下面那行）。只有最新的一筆有用 |
| `read` | 她看到哪一則了（`ref`）。第 2 批 |

### 按鈕
```json
{"type":"command","label":"取消","token":"…","style":"danger","confirm":"要取消這個提醒嗎？","expires_at":1798143000,"state":"ready"}
```
| `type` | 是什麼 | 多帶的欄位 |
|---|---|---|
| `approve` | 同意她動電腦。**永遠是第一顆** | |
| `say`、`choice` | 等於他說這句（建議追問、重查一次、選項） | |
| `command` | 做一件事 | |
| `feedback` | 👍👎 和哪裡不好 | |
| `input` | 按了先跳輸入框 | `title`、`hint`、`max`（字數上限）、`multiline`、`value`（選填，先填在框裡的原值） |
| `select` | 下拉選一個 | `options`：`[{"value":"0","label":"…","chosen":true}]` |
| `link` | 用手機瀏覽器開 | `url`（只有 `https`），沒有 `token` |
| `open` | 開 App 裡的畫面 | `view`（`view_get` 的 `name`，或 `page:<畫面>`），沒有 `token` |

- 逐顆看，不認得的 `type` 那顆略過，其他照樣顯示。
- `confirm` 有字就先問一次，他按確定才送。`style` 目前只有 `danger`，沒有就是一般。
- `unlock` 是 `true`：先請他解鎖手機，成功才送 `action`。和「照這樣做」、關掉「先解鎖再同意」用的是同一道確認；想給哪顆按鈕加上，那顆帶這一欄就好。
- `again` 是 `true`：按完不變灰，可以再按，一次一個新的 `id`。只會出現在 `command`、`input`、`select`；`approve`、`style` 是 `danger` 的、`unlock` 的不會有，看到也當沒有。目前是跳輸入框的那幾顆（提醒我、記住、交辦、新增到價……）。等結果時先擋住連點，結果到了（或等 30 秒）就恢復。「重新整理」是 `open`，本來就能一直按。
- `value`：打開輸入框時先填好、游標放最後。他沒改直接送也照送。沒有這一欄就是空的。
- `view` 是 `page:` 開頭的，是 App 自己的畫面，不叫 `view_get`：`page:panel`（設定頁）、`page:panel/<分頁>`（直接到那一頁）、`page:diary`、`page:calendar`、`page:bond`、`page:search`。不認得的畫面就不畫那顆。
- `expires_at` 過了就變灰。`state`：`ready`（預設）、`done`、`expired`、`off`（現在不能按）。只有 `ready` 能按。

### 卡片
`{"title":"提醒","sections":[{"title":"","lines":["…"],"actions":[…]}],"footer":""}`。
由上往下照順序畫。`lines` 是純文字，一個元素一行（可能折行）。`sections` 的按鈕畫在自己的字下面。一張最多 16 KB、40 個節點（標題、行、按鈕各算一個），深度 6；電腦端先截好。
帶卡片的那一筆，`text` 是同一張卡的純文字版：畫了卡就不要再顯示 `text`（網址卡例外）。不認得的卡片欄位略過。

**提醒的「改」**（第 2 批）：全部用現有的按鈕，沒有新種類，第 1 批的手機也能用（只是輸入框不會先填好）。
1. 提醒卡每一列在「取消」前面多一顆 `command`「改」。
2. 按了，`card_update` 把那張卡換成「改提醒」：上面是現在的內容和時間，下面是 `input`「改時間」、`input`「改內容」（`value` 是現在的值）和 `open`「回提醒清單」。
3. 送出後再來一次 `card_update`，還是「改提醒」這張，已經是新的內容，多一行「改好了，原本是……」，可以接著改另一項。時間看不懂、已經過了、提醒已經響過，也是同一張卡上寫一句，什麼都不改。

### 檔案
`{"id":"f_…","kind":"image|file|voice|chart|apk","name":"報告.pdf","mime":"application/pdf","size":1834221,"sha256":"…","w":1080,"h":1440,"secs":12,"thumb":"f_…","thumb_sha256":"…","thumb_size":18342}`
- 下載：`blob_get`，`part` 從 0 開始，每塊原始資料 512 KB（`parts` 說共幾塊），`data` 是一般 base64。全部拿完比對 `sha256`，不對就丟掉重來。斷線從缺的那塊繼續。`not_found` 代表檔已經換了或清掉了，回到 `status`／那一則重看。
- App 更新檔就是 `status` 的 `app`：`file` 是編號，下載完核對 `sha256` 再交給系統安裝。
- 欄位：`w`、`h`（圖才有）、`secs`（語音才有，整數秒）、`thumb`（小圖的編號，也用 `blob_get` 拿）、`thumb_sha256`、`thumb_size`（小圖自己的，不是原圖的）不知道就是 `null`。三個一起有、一起沒有；拿到編號卻沒有 `thumb_sha256` 就當作沒有小圖。沒有小圖就直接拿原圖：正式的電腦只給 200 KB 以上、不是 GIF 的圖做小圖（長邊 720 的 WebP），月曆的照片沒有；假伺服器的圖都有。`name` 已經整理過，可以直接當檔名。
- 手機只能用編號要檔，不能給路徑。她送的檔留 30 天，他傳的傳完 24 小時後清掉（這段時間換一支手機也拿得到）。過期、清掉的回 `not_found`：手機有存就用自己存的，沒有就寫「檔案過期了」。

**傳檔給她**（第 3 批，`caps` 有 `upload` 才能傳）。一次最多 8 個、每個最多 20 MB，一個檔一輪：
1. `blob_begin` `{"id":"UUID","kind":"image","name":"IMG_1.jpg","mime":"image/jpeg","size":1834221,"sha256":"小寫 64 碼"}` → `{"ok":true,"file":"f_u…","missing":[0,1,2,3]}`。`kind` 是 `image` 或 `file`。`id` 一個檔一個，重送用同一個。
2. `blob_put` `{"file":"f_u…","part":0,"data":"base64"}` → `{"ok":true}`。每塊原始資料剛好 512 KB（524288 位元組），最後一塊是剩下的。順序不拘、可以同時傳兩塊、同一塊重送沒關係。
3. `blob_end` `{"file":"f_u…"}` → `{"ok":true,"file":{…}}`，`file` 是上面那個格式。
4. 全部傳完，把每個 `file.id` 放進 `messages` 的 `files`，和一句話一起送。只有圖沒有字也可以。他這句會從 `events` 回來（`self:<id>`），帶同樣的 `files`。

- **斷線**：用同一個 `id` 再叫一次 `blob_begin`，只補 `missing` 裡的；`missing` 是空的就直接 `blob_end`。已經傳完的也這樣叫，會拿到一樣的 `file` 和空的 `missing`。24 小時沒傳完的會清掉，同一個 `id` 就從頭來。
- 換了內容（大小或 `sha256` 不同）要用新的 `id`；用舊的回 `bad_request`。
- `messages` 送出去之後，那些檔不用再傳：重送 `messages` 用同一個 `id`、同樣的 `files`。

| 哪一支 | `why` | 手機怎麼做 |
|---|---|---|
| `blob_begin` | `too_big` | 超過 20 MB，不要再送。手機先擋 |
| `blob_put` | `bad_request` | 那一塊的大小不對、不是 base64，或 `part` 超出範圍 |
| `blob_put`、`blob_end` | `not_found` | 編號不對或過期了：從 `blob_begin` 重來（同一個 `id`） |
| `blob_end` | `missing` | 多帶 `"missing":[…]`：補那幾塊再 `blob_end` |
| `blob_end` | `bad_sum` | 內容和 `sha256` 不一樣，也帶 `missing`（全部）：重算一次，從 `blob_begin` 重來，同一個 `id` 可以 |
| `messages` | `not_found` | 有一個檔不在了，整句沒有送：全部檔用原本的 `id` 走一次 `blob_begin`，補好再送 |
| `messages` | `too_big` | 超過 8 個 |
| 全部 | `busy` | 等一下用同一個 `id`／同一塊再送 |
| 全部 | `unsupported` 或 404 | 電腦還沒有這個功能 |

**她送的檔**（`caps` 有 `files`）：一則訊息的 `files`，`kind` 可能是 `image`、`file`、`chart`（她畫的圖表，一定是圖）。通常自己一則，`text` 是空的；有檔案沒附上時 `text` 會寫一句，照樣顯示。手機的 `can` 沒有那個種類，電腦就改寫成「還有 n 個檔案，這版 App 還收不了。」，和以前一樣。很長的答案：字照樣全部送到（可能分好幾則），最後一則另外附全文檔 `answer.md`，深度研究是 `deep-research.md`，給他存或轉傳用。她主動說的話帶圖也一樣：字先到，圖晚幾秒另外一則。

**語音**（`caps` 有 `voice`）：`kind` 是 `voice`、`mime` 是 `audio/mp4`（m4a），`secs` 是幾秒。自己一則，`text` 是空的，在她那句話之後到。念的就是她剛說的那句，字已經在前面，所以手機 `can` 沒有 `voice` 時這一則不會來。全部下載完再播。要不要出聲是她決定的；「聽語音」那顆是一般的 `command` 按鈕，按了走 `action`。

### 網址卡（第 3 批，`caps` 有 `link_preview`、手機 `can` 有 `link_card`）
她的話裡有網址時，字先到；電腦抓到標題之後再來一筆 `card_update`，`ref` 是那一則：
```json
{"kind":"link","title":"一隻貓坐在鋼琴上","image":"f_u…","footer":"新聞網",
 "sections":[{"title":"","lines":["簡短的描述"],"actions":[{"type":"link","label":"打開","url":"https://…"}]}]}
```
- 畫在那一則的字**下面**，字照樣顯示。整張卡按下去就是打開那個 `link`。`image` 用 `blob_get` 拿，可能是 `null`，`image_sha256`、`image_size` 是它的雜湊和大小；`footer` 是網站名字；`lines` 可能是空的。
- 一則最多一張（第一個網址）。抓不到、指向家裡或這台電腦的，就沒有卡，字裡的網址照樣要能點。
- 手機**不要自己去抓**網址的標題或圖。

### 地圖（第 3 批，`caps` 有 `map`、手機 `can` 有 `map`）
她講到要去的地方、想給他地圖時，那一則（或把「處理中…」換成答案的 `edit`）會帶 `"map":{"q":"店名或地址","label":"店名"}`。手機在那一則下面放一顆「在地圖打開 <label>」，**他按了才開**地圖 App：`geo:0,0?q=<q，網址編碼>`。不要自動開，也不用帶他的位置。

### 歷史和搜尋（第 2 批）
`history`：往上捲、或從搜尋結果跳到某一天。
- 送 `{"limit":50}` 拿最新的一頁。之後 `{"before":"<next>","limit":50}` 往舊的翻，`{"after":"<newer>","limit":50}` 往新的翻，`{"around":"<某一則的 key>","limit":50}` 拿那一則前後各一半。`before`、`after`、`around` 最多帶一個，帶兩個回 `bad_request`。`limit` 最多 50，帶更大的當 50。
- 回：
```json
{"ok":true,"items":[…],"next":"游標","more":true,"newer":"游標","more_newer":false}
```
- `items` **由舊到新**，每一筆和 `events` 的一筆同樣的欄位，另外：
  - `"past":true`，`seq` 是 `null`。不跳通知、不算未讀、不動 `ack`，也不要拿來當 `events` 的位置。沒有按鈕和卡片。
  - 她的一整輪回話是**一筆**（電腦封存時就是一筆），不是一個一個泡泡；`key` 是 `past:…`。他的那句 `key` 是 `self:…`。
  - `from`：`app`、`discord`、`pet`，或空字串：很早以前的，不知道在哪裡說的，就不要標。之後可能有別的字，不認得也不標。
  - `files` 都是空的；圖片在字裡會寫成一句話。這支手機自己還有那一則就用自己的。
- 翻到底：`more` 是 `false`。往新的翻到底：`more_newer` 是 `false`。這時的游標不用理。完全沒有就 `items` 是空的。
- 游標是電腦給的一串字，原樣帶回，不要解讀；和 `events` 的 `seq` 無關，也不能拿 `search` 的來用。電腦重開還能用；看不懂的游標當成從最新的開始。
- **和手機裡已經有的對掉**：`key` 一樣，或同樣是她的、`request_id` 不是空的而且一樣，就是同一輪，留手機原本的（那邊有泡泡、按鈕、表情）。之後 `events` 才送來同一輪的，以 `events` 的為準，把 `past` 那筆拿掉。
- `around` 可以用 `search` 給的 `key`，也可以用手機裡泡泡的 `key`。找不到回 `why:"not_found"`。

`search`：
- 送 `{"q":"貓","limit":20}`，下一頁帶 `"before":"<next>"`。`q` 去掉頭尾空白後 1 到 100 字，空的或太長回 `bad_request`（手機先擋，不要送）。`limit` 最多 50。
- 回：
```json
{"ok":true,"next":"游標","more":false,"items":[
 {"key":"past:…","role":"her","from":"discord","at":1797600000,"text":"那隻貓後來又更胖了",
  "context":{"before":[{"role":"me","text":"那隻貓後來呢"}],"after":[]}}]}
```
- `items` **由新到舊**。`text` 是那一段（最多 240 字），`context` 是前後各一則（最多 80 字，可能是空的）。要標出找到的字就在 `text` 裡找 `q`；找不到就不標（之後可能會找意思相近的）。
- 點一筆就用它的 `key` 叫 `history` 的 `around`。
- 沒有找到是 `{"ok":true,"items":[],"more":false}`，不是錯誤。

### 設定頁（第 2 批）
設定頁和她的小日記就是電腦上那兩頁，App 拿 HTML 放進自己的 WebView；頁面不連網，要資料都經過 App。

| 路徑 | 送 | 回 |
|---|---|---|
| `panel_page` | `{"name":"panel","have":"手機存的版本碼，沒有就空的"}` | `{"ok":true,"version":"…","html":"…"}`；版本一樣就沒有 `html`，用手機存的 |
| `panel_state` | `{}` | `{"ok":true,"data":{…}}` |
| `panel_status` | `{}` | `{"ok":true,"data":{…}}` |
| `panel_act` | `{"id":"UUID","op":"dlv_chat_split","value":"on"}` | `{"ok":true,"data":{"state":{…},"notice":"改好了。"}}`；「現在看早報」是 `preview`，不是 `notice` |
| `panel_pet_chats` | `{"n":30,"bubbles":false}` | `{"ok":true,"data":{"items":[{"at","said","reply","auto"}],"counts":{"chats","bubbles"}}}` |

- `name` 是 `panel` 或 `diary`。HTML 裡沒有任何鑰匙，可以存在手機；`version` 不同才會再給一次。設定頁大約 320 KB。
- `data` 是頁面自己用的，內容和電腦設定頁的同名介面一樣，手機不要解讀，原樣交給頁面。例外是 `panel_diary`：App 自己的日記頁可以直接用上面寫的欄位。`day` 空的＝最近寫的那天；`version` 是 `versions` 裡的 `id`，`null`＝那天最新的；那天沒有就 `entry` 是 `null`。

**每一項都能改**：沒有變灰、沒有只准關、不用先解鎖。關 App 自己的開關（`xl_app_on`）前，頁面用 `confirm()` 問一句；WebView 要能跳確認框。

**`panel_act` 的 `id`** 由 App 產生，頁面不用給。斷線用同一個 `id` 重送：只做一次，回同樣的結果；電腦剛好重開過就回現在的 `state`、空的 `notice` 和 `"duplicate":true`。沒做成的（例 `busy`）不算用掉。有些動作要做一陣子（備份），HTTP 逾時設 60 秒。

**頁面和 App 之間**（兩頁都一樣，和第 1 批內嵌外殼用同一條）：
- 頁面叫 App：`XlApp.postMessage('{"id":7,"op":"panel_act","body":{"op":"work","value":"on"}}')`。`id` 是頁面自己數的號碼。
- App 走加密通道問電腦，再叫頁面 `window.xlReceive({"id":7,"answer":<電腦回的整包>})`。每一個都要回；連不上就回 `{"id":7,"answer":{"ok":false,"why":"offline","say":"連不上電腦。"}}`（`offline` 只在這裡有，電腦不會給）。
- App **只接** `panel_state`、`panel_status`、`panel_act`、`panel_diary`、`panel_pet_chats`、`open` 這六個，別的一律不理：頁面不能替他傳話、不能替他同意。
- `{"id":8,"op":"open","body":{"page":"diary"}}`：請 App 開自己的畫面（`page` 就是 `page:` 後面那段）。回 `{"id":8,"answer":{"ok":true}}`。
- App 要頁面直接到某個分頁：頁面回來要第一份資料之後，叫 `window.xlReceive({"tab":"mem"})`。分頁：`home`、`chat`、`mem`、`pet`、`voice`、`remind`、`sys`。不認得的頁面不理。

### 我們的事和月曆（第 2 批）
只有她自己記下來的東西。**沒有分數、沒有等級、不算連續幾天、不說哪天沒來**；手機也不要自己算。

`bond`（一顆珍珠＝一件她記下的我們的事）：
- 送 `{"limit":50}`，下一頁帶 `"before":"<next>"`。
- 回 `{"ok":true,"items":[{"id":12,"at":1797600000,"text":"一起看完了那部很長的片"}],"next":"游標","more":false}`，新的在前。`text` 是她寫的原句。她改正或收回的不會出現。沒有就是空的。

`calendar`（我們的月曆）：

  - `days` 只有有東西的日子，由舊到新。沒列到的日子就是一般的格子，不要另外標。
  - `first`：最早有東西的月份，再往前就不用翻了。完全沒有是空字串。
那天沒寫日記 `diary` 是 `null`。`photos` 是「檔案」那節的格式，用 `blob_get` 拿圖；`thumb` 沒有就是 `null`，直接拿原圖。日記的舊版本用 `panel_diary`。
- `month`、`day` 剛好帶一個，格式不對回 `bad_request`。日期都是台灣時間。

### 房間（第 4 批）
她說什麼、要不要說都由她決定。手機不准自己編她的台詞，也不要算親密分數。

**摸她、餵她：`touch`**（餵要 `caps` 有 `feed`）
```json
送 {"id":"5b1c…","part":"head","kind":"pat","n":3,"at":1798142400}
回 {"ok":true,"say":"再摸我要睡著了喔"}

送 {"id":"77aa…","part":"face","kind":"feed","what":"布丁","n":1,"at":1798142460}
回 {"ok":true,"say":""}
```
- 舞台的 `legs` 送 `leg`；搖手機送 `part:"body"`、`kind:"shake"`；抱送 `part:"hug"`、`kind:"hug"`。連續摸同一個地方，停手後合成一筆，`n` 是次數。
- `what`：餵的是哪一種點心，顯示的名字，20 字內。沒帶也收。她會知道是餵了什麼。
- `say`：她現在說的一句，**先做動作，這句回來再顯示在她旁邊的泡泡**，幾秒後收掉，不要存進聊天。空字串就是她沒說話，手機不要自己補一句。連不上時只做動作，用同一個 `id` 重送；晚到的 `say`（超過 10 秒）不要再顯示。
- `caps` 有 `play`：陪她玩也要送，她才記得。玩泡泡球 `kind:"play"`、靠軟墊 `kind:"rest"`、把她拖到別的地方 `kind:"drag"`、縮成玻璃球 `kind:"orb"`，都送 `part:"body"`。同一種停手後合成一筆，`n` 是次數。電腦沒報 `play` 就不要送（舊的電腦會當成點了一下）。

**別的互動：`facts` 的 `act`**（要 `caps` 有 `acts`）
```json
{"kind":"act","what":"island","name":"泡泡關","n":1,"at":1798142460}
```
- 他做了、又沒有別的介面會送的事都送一筆，她會記得，也翻得到。`what` 只收這些：`room`（換房間的樣子）、`float`／`float_off`（叫她到手機畫面上、收起來）、`voice`（聽了她的語音）、`island`（在鯨嶼上玩，`name` 是什麼時候或碰了什麼）、`side`（側邊小窗）、`summon`（當助理叫出來）、`widget`（從桌面小工具點進來）、`chart`、`file`、`photo`（打開她給的）、`diary`、`bond`、`calendar`、`album`（手帳）、`daily`（她的日常）、`status`（她的狀態）、`past`（翻舊對話、搜尋）（看了那一頁）、`move`（點一個動作看她做）、`keep`（存到手機）、`share`（分享出去）、`copy`（複製她說的話）、`link`、`map`（點開她給的）。不認得的會略過。
- `name` 選填，20 字內（換成什麼、哪一關）；`n` 選填，次數。同一件連著做，停手後合成一筆，不要每一下都送。連不上就留著，用同一個 `id` 再送。
- standby 開著時電腦不記這些，手機照送就好。

**她的臉：`her.face`**（`caps` 有 `face`）
`status.her`、`presence` 的 `extra`、`widget` 都有。值是舞台的情緒名：`calm`、`happy`、`shy`、`sad`、`angry`、`surprised`、`confused`、`smug`、`sleepy`、`worried`、`dizzy`。空字串或不認得＝平常的臉。這是她自己記下的心情，電腦和手機都不另外猜。`state` 是 `asleep` 就睡著，這時 `face` 不用看。
```json
{"state":"working","mood":"開心","doing":"在幫你做事","face":"happy"}
```

**她帶的動作：`act`**（手機 `can` 要有 `act`、`caps` 有 `act`）
她回話時可以挑一個動作，放在那一輪最前面那一筆（`type` 是 `message` 或 `edit`）：
```json
{"seq":901,"key":"…","type":"message","role":"her","text":"好啦，轉給你看","act":{"id":"m:转圈","name":"轉圈"}, …}
```
- `id` 是手機自己報上去的（見下一段）。找不到就略過，字照樣顯示。
- 只在那一筆剛到（`at` 在 60 秒內）、而且看得到舞台時做一次；補收的舊訊息不要做。
- 一個小時能帶幾次由電腦管（設定頁「回話時她可以自己選一個動作做」「她自己動每小時最多幾次」），手機不用再擋。

**動作清單：`moves`**（`caps` 有 `moves`）
手機把舞台做得出來的動作報上來，名字和開關存在電腦（換手機也在）。
```json
送 {"list":[{"id":"e:04 脸红","name":"04 脸红","kind":"face"},{"id":"m:转圈","name":"转圈","kind":"move"}]}
回 {"ok":true,"most":24,"moves":[{"id":"e:04 脸红","name":"臉紅","kind":"face","on":true},
                              {"id":"m:转圈","name":"轉圈","kind":"move","on":true}]}

送 {"set":[{"id":"e:04 脸红","name":"害羞"},{"id":"m:转圈","on":false}]}
回 {"ok":true,"most":24,"moves":[…整張清單，改好的…]}

送 {}
回 整張清單
```
- `list`：整份換掉，最多 60 個。`id` 80 字內、由手機決定，之後不要改（建議 `e:<表情檔原名>`、`m:<動作檔原名>`）；`name` 是原名；`kind` 是 `face` 或 `move`。同一個 `id` 他改過的名字和開關會留著。舞台載入完、或角色包換了再送就好，不用每次打開都送。
- `set`：只改列出來的。`name` 最多 20 字，空字串是改回自動取的名字；`on` 是她能不能用。`list` 和 `set` 可以一起送，先換清單再改。
- 回的 `moves` 順序同 `list`。電腦會把原名整理成看得懂的名字，看不出是什麼的、像零件開關的預設關。同名的會加編號（「臉紅」「臉紅 2」）。
- 開著的超過 `most` 個時，她只看得到最前面 `most` 個。
- 「試一下」手機自己做，不用問電腦。重送結果一樣，不用帶 `id`。

**還在 App 裡：`facts` 的 `app_stay`**（`caps` 有 `stay`）
```json
{"id":"UUID","items":[{"kind":"app_open","at":1798142400}]}
{"id":"UUID","items":[{"kind":"app_stay","at":1798142400,"until":1798143300}]}
```
- `at` 是這次打開 App 的時間，`until` 是現在。這次開著滿 15 分鐘送第一筆，之後每 15 分鐘一筆，`id` 每筆新的；螢幕關掉、切走超過 2 分鐘就算這次結束。
- 白天也照送：是不是半夜由電腦看。她只會在半夜知道一次「他在 App 多久了」，要不要說由她決定，手機不要跳任何提醒。

**開場可以點的話題：`openers`**（`caps` 有 `openers`）
```json
送 {}
回 {"ok":true,"items":["想跟你說說我今天","幫我理一理今天要做的事","隨便講點什麼給我聽"]}
```
只有還沒在 App 跟她聊過才有三句，聊過就是 `[]`。手機自己的對話是空的時候才問；點了就照平常 `messages` 送出那句，然後收掉。

**她做事的步驟：`extra.steps`**（`caps` 有 `steps`）
她真的動了電腦或上網查東西的那一輪，最後一則會帶：
```json
{"type":"message","text":"改好了，你開來看看","extra":{"steps":["看檔案","改檔案","跑指令"]}, …}
```
照做的順序，同一種只列一次，是電腦記的帳，不是她寫的。摺起來顯示在那一則下面。一般聊天沒有這一欄。不會有路徑、指令內容和金鑰。

**桌面小工具：`widget`**（`caps` 有 `widget`）
```json
送 {}
回 {"ok":true,"state":"idle","face":"happy","doing":"在滑脆","text":"那隻貓又更胖了","at":1798142400}
```
`text` 是她最後在聊天室說的一句（80 字內，太長會截），`at` 是那句的時間，沒說過是空字串和 `0`。連不上就留著上次的畫面。


### 交代的事（第 5 批）
只列他交代她做的事，她自己心裡惦記的不在這裡。

**清單：`work`**（`caps` 有 `work`）
```json
送 {"before":"","limit":20}
回 {"ok":true,"next":"…","more":true,"items":[
     {"id":"xlh-app-5b1c…","state":"doing","text":"幫我比較三台除濕機","at":1798142400,"from":"app","why":"","due":0,
      "can":["cancel","due"],"steps":["上網查"],
      "helpers":[{"id":"h1","name":"查價錢","doing":"上網查","state":"doing","can":["stop"]}]},
     {"id":"…","state":"failed","text":"幫我查明天高鐵還有沒有位子","at":1798141500,"from":"discord","why":"模型那邊等太久沒回",
      "due":1798200000,"can":["retry","due"],"steps":[],"helpers":[]}]}
```
- `state`：`asking` 她停下來問他、他沒回就做不下去（放在「還沒做完」，不是沒做成）、`doing` 正在做、`waiting` 等著做、`partial` 只做到一半、`failed` 沒做成、`cancelled` 他取消的、`done` 做完。不認得的當 `failed` 顯示。照這個分區，`why` 是一句白話的原因，空的就不顯示。
- 等他回的、進行中和等著的只在第一頁（`before` 是空的），依這個順序排在最前面；其他由新到舊。往下翻把 `next` 原樣帶回 `before`。
- `text` 是他當時說的（最多 300 字）。`at`：等著和正在做的是他說的時間，其他是最後有動靜的時間。`from` 是在哪裡說的：`app`、`discord`、`pet`，空的就是不知道。
- `due`：他設的期限（秒），`0` 是沒設。過了電腦不會自己取消、也不會催，手機標紅就好；她知道這個期限。
- `can`：這一件現在能做什麼。沒有的就不要放那顆。
- `steps` 和「房間」的 `extra.steps` 一樣，進行中的是做到目前為止的。`helpers` 只有 `caps` 有 `helpers`、她真的派了幫手時才不是空的：`doing` 是那個幫手最近在做的（白話，可能是空的），`state` 是 `doing`、`done`、`stopped`、`failed`。
- 不會主動推。畫面開著、清單裡有 `doing` 或 `waiting` 時，每 5 秒問一次；沒有就不用一直問。

**動一件：`work_act`**
```json
送 {"id":"UUID","op":"cancel","work":"xlh-app-5b1c…"}
送 {"id":"UUID","op":"retry","work":"…"}
送 {"id":"UUID","op":"due","work":"…","due":1798200000}
送 {"id":"UUID","op":"stop","work":"…","helper":"h1"}
回 {"ok":true,"say":"取消了。"}
```
- `cancel` 真的停下那一件，別的事和聊天不受影響。已經做的不會自動還原，她會說做到哪。
- `retry`：等於他把那句話再說一次，電腦存成 `role:"me"`、`key:"self:<id>"` 從 `events` 送來，之後是新的一件。**不等於同意動電腦**，要核准的照舊會再問。當時附的檔案還在電腦上才會一起帶。說過一次的那件就不能再按（`can` 是空的，`why` 是「已經再說一次了」，再送回 `used`），要再試就按新的那件；停在等他確認的也不能按。同一個 `id` 重送照樣回 `ok`。
- `due`：`due` 是 `null` 或 `0` 就是拿掉。`stop` 只停那一個幫手。
- 失敗：`used`（剛好做完了、或已經取消過，重新拿一次清單）、`not_found`、`busy`（用同一個 `id` 再送）。

### 明信片（第 5 批）
她滑到、讀到、想起什麼時自己決定寫不寫。沒有固定時間，也不要在手機上催她寫。

**寄到的時候**：聊天裡來一則 `kind:"proactive"`，`text` 是她寫的，有圖就在 `files`，另外帶：
```json
{"type":"message","kind":"proactive","text":"路上看到這個，想給你看。","files":[…],"extra":{"postcard":{"id":"7","about":"滑脆看到的"}}, …}
```
看不懂 `postcard` 的手機當一般訊息顯示就好。

**手帳頁：`postcards`**（`caps` 有 `postcards`）
```json
送 {"before":"","limit":20,"kept":false}
回 {"ok":true,"next":"3","more":true,"unread":1,"items":[
     {"id":"7","at":1798142400,"text":"路上看到這個，想給你看。","about":"滑脆看到的","image":{…}|null,"kept":false,"read":false}]}
```
- 由新到舊，`next` 原樣帶回 `before`。`kept:true` 只列收藏的。`unread` 是全部還沒看的張數。
- `image` 是「檔案」那節的格式，用 `blob_get` 拿，不會過期；沒圖是 `null`。`about` 是她寫的來源，可能是空的。

**收藏、看過：`postcard_act`**
```json
送 {"id":"UUID","op":"keep","card":"7"}
回 {"ok":true,"say":"收進手帳了。"}
```
`op`：`keep` 收藏（也算看過）、`unkeep` 拿掉、`read` 看過了。她會知道他收藏了哪一張。

### 現在別吵我（第 5 批）
`caps` 有 `quiet`。用 `facts` 送，手機自己在這段時間把她的通知靜音（訊息照收、照存）：
```json
{"id":"UUID","items":[{"kind":"quiet","at":1798142400,"until":1798149600}]}
{"id":"UUID","items":[{"kind":"quiet","at":1798143000,"until":0}]}
```
`until` 是到幾點，最久 24 小時；`0` 或過去的時間是取消。她會知道，要不要先不說由她決定。系統通知（提醒、到價、更新）不用靜音。桌寵的勿擾在 `computer` 那張卡，兩邊分開。

### 手機上的事
`caps` 有 `phone`。通知和用了哪個 App 用 `facts` 送，跟電量、走路同一條；電腦存進她的資料庫，寫進她的脈絡，要不要提由她決定：
```json
{"id":"UUID","items":[
 {"kind":"notice","id":"同一則通知固定的編號","at":1798142400,"pkg":"com.example","app":"外送","title":"…","text":"…"},
 {"kind":"using","at":1798142400,"until":1798142700,"pkg":"com.example.video","app":"影片"}]}
```
`notice`：同一個 `id` 重送只存一筆。一次性驗證碼手機先換成 `［驗證碼已遮］`（`XlNoticeCode.kt`），電腦收到再看一次（`app_phone.py:mask`），兩邊共用例子 `stack/app/test/notice_vectors.json`。`using`：同一次使用重送時只把 `until` 往後推。

相簿和行事曆她想看才看。手機 `can` 有 `wants` 時，`events` 的回應可能帶：
```json
{"wants":[{"id":"…","what":"photos","n":12},{"id":"…","what":"photo","photo":"123"},{"id":"…","what":"calendar","days":7}]}
```
手機做完送 `phone_answer`：`{"id":"…","answer":{"ok":true,…}}` 或 `{"id":"…","answer":{"ok":false,"why":"permission|paused|not_found"}}`。8 秒沒回會再帶一次同一個 `id`；手機同一個 `id` 只做一次。只讀，沒有改、刪、按的動作。standby 開著時資料照收照存，她的工具不看。

哪個 App 的通知不用再跟她說，她用自己的工具決定，電腦記著：通知照送、照存，只是不主動帶給她。`caps` 有 `phone_muted` 時手機可以問：
```json
{"back":""}
{"ok":true,"apps":[{"app":"購物","at":1798142400,"say":"購物 的通知"},{"app":"LINE｜團購","at":1798142000,"say":"LINE 裡「團購」的通知"}]}
```
只關一個人或群組時，`app` 是「App｜名字」（名字就是通知標題）；給人看的字用 `say`，`back` 照填 `app`。

`back` 填 `app` 那一串就是他把那一個改回會跟她說（她會知道是他改的），回改完的清單；重送一樣，沒有那一個也回清單。電腦的設定頁在「她自己調過的」看得到同一份。

### 她的外觀
`caps` 有 `looks`。電腦去創意工坊逛和下載，手機只跟電腦拿：
- `looks`：`{"words":"","after":0}` → `{"ok":true,"looks":[{"id","name","sha","author","license","source","about","size","at","cover":{"file","sha256","size"}}],"total":120,"next":12}`，一頁 12 個，沒有下一頁 `next` 是 `null`。
- `look_get`：`{"look":"id"}` → `{"ok":true,"file":"f_w_…","sha256":"…","size":…}`，再用 `blob_get` 拿（跟她送的檔同一條）。下架、連不到、檢查沒過：`{"ok":false,"why":"gone|network|bad","say":"…"}`。
- 手機放好、換上之後，用 `touch` 那條告訴她（`act` 是 `look`）。

### ack
存進手機資料庫**之後**才送。`upto`＝存好的最大 `seq`，`read`＝看過的最大 `seq`（可省略）。`box` 不同會回 `{"ok":false,"why":"box"}`，什麼都不動。

## 重送
每一支都可以放心重送，所以不檢查時間，也不擋重播：`messages` 用 `id` 去重；`approve` 同一顆按幾次都只做一次，結果一樣；`ack` 只會往前；`action`、`react`、`touch`、`facts`、`panel_act`、`work_act`、`postcard_act`、`blob_begin` 用 `id` 去重；`blob_put` 同一塊、`blob_end` 同一個檔重送結果一樣；`events`、`status`、`view_get`、`blob_get`、`history`、`search`、`bond`、`calendar`、`openers`、`widget`、`work`、`postcards` 和其他 `panel_*` 不改東西；`moves` 重送結果一樣；`touch` 重送會拿到同一句 `say`（電腦重開過就是空的）。`jti` 每次要換新，`id` 重送時不換。

## 沒加密的回應
只有這幾種，body 是 `{"error":"…"}`：

| HTTP | `error` | 手機怎麼做 |
|---|---|---|
| 401 | `unpaired` | 顯示「這支手機沒有配對」，讓他重掃。**不要自動刪金鑰和對話**：網址錯了、換人用那個網址也會這樣 |
| 404 | `not_found` | 網址不是夥伴的，當連線失敗 |
| 413 | `too_large` | 整包超過 1,000,000 位元組，不重送。一塊 512 KB 的 `blob_put` 包好大約 933,000 |
| 5xx 或連不上 | — | 等越久再試 |

## 換網址的連結
通道突然斷掉時（電腦重開也算），新網址從外面真的打得開之後，Discord 會有一則 `https://<新網址>/app/v1/open#<JWE>`。打開是一頁說明和一顆按鈕，按鈕打開 `buddy://addr?t=<JWE>`。

App 收到 `buddy://addr?t=…`：用自己的 `key` 解開（`typ`＝`xl1+addr`、`htu`＝`addr`、`kid`＝自己的 `device_id`），內容 `{"url":"https://…","n":5}`。下面任何一項不成立就不換，舊網址留著：解得開、`n` 比手機記的大、`url` 是只有主機的 `https`。**只信解開的 `url`，不信連結外面的網址。**

不用他點也行：App 有通知存取權時，Discord（`com.discord`、`com.discord.ptb`、`com.discord.canary`）的通知裡有 `/app/v1/open#<JWE>` 就自己照上面驗，過了馬上換、馬上連。
- 從通知原文找（內文、展開的、一行一行的、對話裡每一則），不管字多長；一則裡有好幾支手機的就逐條試，只有自己那條會過。
- 監聽剛接上時已經掛在通知列的也看，不管讀過沒有。他把 Discord 關掉不給她看、或整個暫停時照做：只在手機裡用，不送出去。別的使用者設定檔、還沒配對的不看。
- 換成的那一則不當成 `notice` 送。其他任何通知裡的那串字（別支手機的、過期的、別的 App 轉貼的）都換成 `［連結已拿掉］` 才送，也不記進 `guard`。
- 通知被切短、沒收到、沒給權限時，照舊點連結。所以那則訊息的連結排在最前面，@ 他放在最後：一支手機時整則 400～490 字，連結在第 355～442 字結束（看網址多長）。Android 自己一欄只留 1024 字，放得下兩支手機的。
- 電腦版 Discord 判定他在用時，手機不跳通知（使用者回報：https://www.github.com/xaviergmail/DiscordNotificationDebug ）。所以還有手機沒接回來（沒用 `addr_n` 報新號碼）就再貼：第一次後 30 分鐘、2 小時、6 小時，之後每 12 小時；貼新的刪上一則，都接回來就停。電腦重開接著算；又換了網址就馬上貼新的，之後照原本的時間。每支手機各算各的；一支 7 天都沒接回來就不再為它貼，它接回來或又換了網址再從頭算。不用了的手機還是解除配對最乾淨。

## 假伺服器
手機端測試用，門口、收件匣、加密、配對都是真的，只有腦是假的。只聽 127.0.0.1，資料關掉就沒了，不碰任何正式資料。在 `stack/bridge` 下跑：

```
<專案資料夾>\runtime\apptools\venv-app1\Scripts\python.exe -X utf8 tests\app1_fake_server.py --port 15964 --pair-file <暫存資料夾>\pair.txt
```

- 門口 `http://127.0.0.1:15964`，配對頁 `http://127.0.0.1:15965/`（埠號是門口加一）。
- `--pair-file` 的檔裡永遠是一條還能用的配對連結（用掉 15 秒後或快過期時自動換新的），自動測試讀它就好。
- `--apk <檔案>` 可以試配對頁的下載 QR，也會出現在 `status` 的 `app`，可以用 `blob_get` 下載。不給就用一個 1.3 MB 的假檔（`code` 9999、不能安裝）。
- 帶 `guard` 會回 `guard_ok`，和正式的一樣（不寫 `guard_events`）。
- 傳一般的話：一秒後 `typing` 變 `true`，陸續回兩則。下面這幾句有特別反應：

| 傳 | 會怎樣 |
|---|---|
| `按鈕` | 回一則帶「照這樣做」的；按了回「好，做完了。」 |
| `主動` | 五秒後她主動傳一則（`kind` 是 `proactive`） |
| `長文` | 回一則 5,400 字的 |
| `忙` | 回 `busy` |
| `選項` | 回一則帶三顆 `choice` |
| `建議` | 回一則帶兩顆 `say` 和 👍👎（`feedback`）；按 👎 會再問哪裡不好 |
| `卡片` | 回一張各種按鈕都有的卡（含不認得的種類，手機要略過）。「可以一直按」是 `again`，每按一次回「第 n 次。」 |
| `/menu`、`/ui remind` | 真的功能選單、提醒卡。提醒每一列有「改」；「新增提醒」填一次多一個（`again`） |
| `/dsh on`、`/dsh off` | 直接開關工作模式，回一則換成工作模式卡的。`work` 那張卡上也有同一顆 |
| `處理` | 先來「我想一下…」，三秒後用 `edit` 改成答案 |
| `收回` | 來一則，三秒後 `retract` |
| `表情` | 她在你這句上按 😂 |
| `引用` | 她引用你這句回 |
| `系統` | 一則 `room:"system"` |
| `日常` | 一則 `room:"daily"` |
| `狀態` | `presence` 換一種（輪流） |
| `舊電腦` | `status` 拿掉 `caps` 之後的欄位、新介面回 404；再傳一次換回來 |
| `換網址` | `addr` 變成 `10.0.2.2` 那個，再傳一次換回來 |

第 2 批的假資料（`tests/app1_fake_pages.py`，全是編的）：

| 要試的 | 怎麼試 |
|---|---|
| 歷史翻到底 | 有 130 筆舊的，後面接這次聊的。`limit` 50 往上翻，第三頁 `more` 是 `false`。最早 20 筆的 `from` 是空的，其他輪流是 `app`、`discord`、`pet` |
| 設定頁 | `panel_page` 兩頁都是能動的小頁面，照上面的方式和 App 講話，分頁只有 `home`、`chat`、`mem`、`sys` |
| 都能改 | `spend_cap_claude`、`pet_s_titles`、`work`、`dlv_chat_split`、`rp_quote_reply`、`dlv_proactive_daily`、`backup_now`、`memory_invalid`、`morning_now`（回 `preview`） |
| 一鍵套用 | `preset_apply` 的 `human` 會套，`careful` 含花費上限所以整組不套 |
| 日記 | 三天有寫，其中一天有兩版 |
| 我們的事 | 60 件，兩頁 |
| 月曆 | 昨天有日記和兩張照片（可以下載的 PNG）；40 天前也有，所以上個月或上上個月有東西 |
| 控制台的「設定頁」 | `can` 有 `page` 時，`console` 那張卡最下面多四顆 `page:` 按鈕 |
| 解鎖沒過 | 送了回 `ok`，沒有別的反應 |
| 舊電腦 | 傳 `舊電腦`：上面全部回 404，`caps` 也沒有 |

第 3 批的假資料（全部當場做出來的，圖是一塊一塊顏色、語音是一聲嗶）：

| 傳 | 會怎樣 |
|---|---|
| 帶 `files` 的任何一句 | 她回「收到 n 個檔案：名字（大小）、…」，有字再加一句「你說『…』」。檔案是真的收下、比對過的 |
| `圖片` | 一則字，再一則帶一張 PNG（`image`，640×480） |
| `檔案` | 一則字，再一則帶 1.2 MB 的 `報告.pdf`（三塊，內容是亂的）和 `筆記.txt` |
| `少一個檔` | 一則帶 `筆記.txt`，`text` 是「有 1 個檔案沒附上。」 |
| `圖表` | 一則字，再一則帶 `chart` |
| `語音` | 一則字，一秒後一則帶 2 秒的 `voice`（假的是 wav，正式的是 m4a） |
| `長答案` | 三則字，再一則帶 `answer.md` |
| `網址` | 一則有網址的字，一秒後 `card_update` 補網址卡（有圖） |
| `網址沒圖` | 同上，`image` 是 `null`、沒有描述 |
| `網址抓不到` | 只有字，沒有卡 |
| `地圖` | 一則帶 `map` |
| `檔案過期` | 一則帶一個檔，但編號馬上失效，`blob_get` 回 `not_found` |
| `傳到一半斷掉` | 之後的 `blob_put` 每兩次有一次回 `busy`；再傳一次恢復 |

第 4 批的假資料（`tests/app1_fake_room.py`，台詞是編的）：

| 要試的 | 怎麼試 |
|---|---|
| 摸她有回話 | `head`、`face`、`tail`、`feed`、`hug` 會回一句；`body`、`leg`、`shake` 回空的 |
| 心情和臉 | 傳 `狀態`，五種輪流，`face` 是 `sleepy`、`calm`、`calm`、`happy`、空的 |
| 她帶動作 | 先用 `moves` 報清單，再傳 `動作`：回「好，做給你看。」，第一則帶清單裡第一個開著的。沒有開著的就不帶 |
| 舊訊息的動作不要做 | 傳 `舊動作`：一則 `at` 是一小時前、帶 `act` 的 |
| 動作清單 | 和正式的同一份程式（取名、預設關、編號） |
| 開場話題 | 剛配對時 `openers` 有三句；傳過任何一句就是 `[]` |
| 做事步驟 | 傳 `做事`：兩則，最後一則帶 `extra.steps` |
| 半夜還在 | `app_stay` 送了回 `ok`，沒有別的反應 |
| 小工具 | `widget` 回現在的樣子和她最後一句 |

第 5 批的假資料（`tests/app1_fake_work.py`，全是編的）：

| 要試的 | 怎麼試 |
|---|---|
| 交代的事 | `work`：一件等著、一件沒做成、一件做到一半（有期限）、25 件做完的，`limit` 20 兩頁 |
| 取消、重試、期限 | 對哪一件都行。重試會從 `events` 看到他那句，然後她照常回 |
| 她派幫手 | 傳 `派幫手`：`work` 最前面多一件 `doing`，有兩個幫手，可以各自停；20 秒後做完，那一則帶 `extra.steps` |
| 寄來一張明信片 | 傳 `明信片`（有圖）或 `明信片沒圖`；手帳頁原本就有三張，一張收藏了 |
| 現在別吵我 | 送了回 `ok`，沒有別的反應 |

舊手機（`can` 沒帶）傳同樣的，看到的是「還有 n 個檔案，這版 App 還收不了。」；`舊電腦` 時三支上傳、第 4 批的三支、第 5 批的四支回 404。

手機端整個流程的範例程式是 `tests/app1_phone.py`（傳檔是 `upload`），第 2 批的走法看 `tests/test_app2b2_protocol.py`，第 3 批看 `tests/test_app2b3_protocol.py`，第 4 批看 `tests/test_app2b4_protocol.py`，第 5 批看 `tests/test_app2b5_protocol.py`。
