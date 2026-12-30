# stack/bridge：夥伴的主程式

Discord、手機 App 和桌寵的話都進到這裡，再交給夥伴的大腦（`xl_host.py`，經過 DeepSeek Harness）。
檔名 `line_*` 和資料庫裡的 `channel='line'`（主人的代號）是早期接 LINE 時留下的名字，現在沒有連 LINE。

安裝和啟動看最上層的 `INSTALL.md`。

## 從哪裡看起

| 檔案 | 做什麼 |
|---|---|
| `app.py` | 入口：收訊息、排隊、設定頁的網址 |
| `xl_host.py`、`dsh_service.py` | 大腦：一個一直開著的對話，換模型、換代、工具 |
| `xl_idle.py` | 沒人找的時候自己醒來做事 |
| `line_memory.py`、`xl_bond.py`、`xl_mem_server.py` | 記憶：寫入、找回來、整理 |
| `discord_*.py`、`xl_app*.py`、`app_*.py`、`line_pet*.py` | Discord、手機 App、桌寵 |
| `line_control_page.py`、`line_web_panel.py`、`settings_doc_rows.py` | 設定頁和每個設定的說明 |
| `GUARDS.md` | 程式會硬擋的事和理由 |
| `APP1_PROTOCOL.md` | 手機 App 和電腦之間的通訊格式 |

## 設定頁

電腦上開 `127.0.0.1:18791/panel`，或在 Discord 按「設定頁」：那時才臨時開一條 cloudflared，回一則只有主人看得到的連結，沒人用就自己關。
從外面只進得到 `/panel` 底下，要有主人的金鑰；其他路徑一律 404。

## 大腦

只有一組：一個模型加一個思考程度（`ob_brain.py`），在設定頁選。聊天、查資料、醒來做的事、寫日記和背景的記憶整理都用它。
花費照實際用量記（`line_spend.py`），每月上限在設定頁。

## 個性和背景卡

- 個性在 `stack/persona.md`，另外幾份範本在 `stack/personas/`。
- 關於你的背景卡在 `runtime/user-card.md`，不進 git；沒有這份也能跑。
- 改檔後重開就生效。

## 這裡沒有的東西

評測用的題目和程式（`stack/evals/`）不在這裡，所以沒有每週自動評測。註解如果提到那個資料夾，指的是它。

## 測試

在這個資料夾裡跑，一支一支跑：

```powershell
python -X utf8 -m unittest tests.test_her_name
```

少裝某樣東西時，要用到它的題會跳過，並寫出要先裝什麼。
