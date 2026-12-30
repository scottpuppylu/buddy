TA的 Live2D 角色包、Cubism Core 和 Cubism Web Framework 放在這裡，不進 repo。

三樣都不是這個專案的授權能給的：角色包是作者授權隨 DSH Go 使用（作者 Mao绒绒家园，見包裡的 character.json），
Cubism Core 是 Live2D 專有軟體授權，Framework 是 Live2D 開放軟體授權（包裡的 LICENSE-framework.md）。
這裡不附，要自己準備有授權的角色包。原始連結：https://github.com/ccch1mneyyy/dsh-Go/releases 、https://www.live2d.com/en/sdk/download/web/ 、https://github.com/Live2D/CubismWebFramework 。

編譯時由 tool/build_release.ps1 從 runtime\app1\companion\pack 複製進來：每個檔改成編號（00.bin…），
pack.json 記原本的路徑（檔名有中文和空白，直接當 Android 資產會出問題）。沒有這些檔也編得過，App 會改顯示頭像並寫明原因。
