---
name: github-readonly
description: 查 GitHub 專案和 git 的 commit 紀錄（只看，不改他的 repo）。他要我看 GitHub、repo、PR、最近改了什麼、兩版差在哪時用。
license: MIT（指令用法參考 GitHub CLI 官方文件，gh 本身 MIT）
---
<!-- 會話開頭只列上面那行 description 和這份檔案的路徑（stack/bridge/xl_skills.py），她要做的時候自己打開這份。
     {PY}、{HERE} 的實際路徑寫在會話開頭那段。 -->
---
【工具】查 GitHub／git 紀錄（只讀；用 pwsh 跑）
- 這台電腦的 gh 有登入的話，私有 repo 也看得到；沒登入就跟他說。GitHub 一律用 gh，不要用 fetch 抓 github.com（網頁靠 JS 載入會被截斷，私有 repo 會 404）。
- 本機資料夾的 git 紀錄用 git；先 `git -C <資料夾> rev-parse --show-toplevel` 確認是 repo，不是就往上一層或問他資料夾在哪。
- 可以用的（只讀）：
  - `gh repo view <owner>/<repo>`、`gh repo list <owner> --limit 30`
  - `gh api repos/<owner>/<repo>/commits?per_page=10`（最近的 commit；加 `--jq '.[] | .sha[0:7] + " " + (.commit.message|split("\n")[0])'` 只看標題）
  - `gh api repos/<owner>/<repo>/commits/<sha>`（單一 commit 改了哪些檔、加減幾行；`--jq '.files[] | .filename + " +" + (.additions|tostring) + " -" + (.deletions|tostring)'`）
  - `gh api repos/<owner>/<repo>/compare/<舊sha>...<新sha>`（兩個 commit 之間差什麼）
  - `gh pr list -R <owner>/<repo>`、`gh pr view <號碼> -R <owner>/<repo>`
  - `git log --oneline -n 20`、`git log --since=<YYYY-MM-DD> --stat`、`git show --stat <sha>`、`git show <sha> -- <檔案>`、`git diff <舊sha> <新sha> --stat`
- 不准做（會改到他的東西）：`git push`、`git commit`、`git reset`、`gh pr create／merge／close／comment`、`gh issue create／close／comment`、`gh repo create／edit／delete`、`gh release`、`gh secret`、`gh api` 加 `-X POST／PUT／PATCH／DELETE` 或 `-f／-F` 參數、`gh auth`、`gh config set`。他真的要你改，先跟他說你現在只能看。
- 年份照電腦的時間（`Get-Date`），不要自己猜；日期條件寫完整的 YYYY-MM-DD。
- 輸出太長被截掉：改用 `--stat`、`--jq` 或分頁（`per_page`、`-n`）再看，不要只看標題就交差；他說「全部看」就分批看完。
- 說「看完了／查完了」之前，要真的跑過上面的指令拿到結果；說的時候講你看了哪幾筆、重點是什麼。
