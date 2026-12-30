# 夥伴的手機 App

- 編譯：`powershell -ExecutionPolicy Bypass -File tool\build_release.ps1 -Runtime <runtime 資料夾>`；`-Task test`、`-Task ktest` 跑測試，`-Task shots -Out <資料夾>` 輸出畫面。
- 名字：環境變數 `XL_APP_NAME` 決定桌面圖示、助理、分享選單的字；沒給就用 `android/app/own.properties` 的 `name`，再沒有是「夥伴」。聊天頁、通知、存檔的資料夾用配對來的名字。
- 簽章：`keytool -genkeypair -storetype PKCS12 -keystore my.p12 -alias me -keyalg RSA -keysize 4096 -validity 10000` 做一把，設 `XL_KEYSTORE`、`XL_KEYSTORE_PASSWORD`、`XL_KEY_ALIAS`；沒設才找 `<runtime>\appkeys`。金鑰弄丟就不能更新，只能移除重裝。
- 工具：`<runtime>\apptools` 裡有就用，沒有就用系統裝的：JDK 17（`JAVA_HOME`）、Flutter（`FLUTTER_ROOT` 或 PATH）、Android SDK 36 和 NDK 28.2.13676358（`ANDROID_HOME`，要先用 `sdkmanager` 裝好，編譯不會自己下載）。
- 編譯腳本把自己和它開的 java 固定在低優先權（BelowNormal），最多 4 個工作，結束時停掉 Gradle；快取和暫存都在 runtime 底下。直接跑 `gradlew` 沒有這層保護。
- 對著假的電腦跑整個流程：先開 `stack/bridge/tests/app1_fake_server.py --pair-file <檔>`，`XL_PAIR_FILE` 設成同一個檔再跑 `-Task ktest`；那台會回 `guard_ok` 時加 `XL_GUARD=1`。
- 和電腦的格式：`stack/bridge/APP1_PROTOCOL.md`；測試向量 `test/app1_vectors.json` 和電腦端同一份。
- 部分程式搬自 DSH Go（AGPL-3.0）和 ntfy-android（Apache-2.0），見各檔檔頭和 `stack/third_party/NOTICES.md`。
- 會動的角色（`lib/room/`、`assets/companion/`）：角色包、Cubism Core、Framework 不進 repo，編譯時從 `<runtime>\app1\companion\pack` 複製；那裡沒有檔就編出只有頭像的版本。
