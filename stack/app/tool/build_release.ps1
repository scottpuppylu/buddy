# 編正式簽章安裝檔。工具、快取、金鑰都在 runtime\ 底下，環境變數只在這個行程有效。
# 簽章：有設環境變數 XL_KEYSTORE（和 XL_KEYSTORE_PASSWORD、XL_KEY_ALIAS）就用它，沒有才用 runtime\appkeys。
# 名字：環境變數 XL_APP_NAME，沒給就用 android\app\own.properties 的，再沒有是「夥伴」。
# 工具：runtime\apptools 裡有就用；沒有就用系統裝的（JAVA_HOME、FLUTTER_ROOT 或 PATH 上的 flutter、ANDROID_HOME；NDK 28.2.13676358 要先用 sdkmanager 裝好，編譯不會自己下載）。
# 用法：powershell -File tool\build_release.ps1 -Runtime <runtime 資料夾> [-Task apk|test|shots|analyze|pubget|ktest|emu] [-Out <安裝檔或截圖放哪>]
# emu：只給模擬器的 x86_64 測試包（配對多收 127.0.0.1），一定要給 -Out，不能當安裝檔交出去。-Entry 換另一個進入點。
# -Only：只跑一部分。test 給測試檔，shots 給畫面名稱（正規表示式），ktest 給類別名稱。
param(
  [Parameter(Mandatory=$true)][string]$Runtime,
  [ValidateSet('apk','test','shots','analyze','pubget','ktest','emu')][string]$Task = 'apk',
  [string]$Out = '',
  [string]$Entry = 'lib/main.dart',
  [string[]]$Only = @()
)
$ErrorActionPreference = 'Continue'
$Only = @($Only | ForEach-Object { $_ -split ',' })  # -File 傳進來的 a,b 是一整串
if ($Task -eq 'emu' -and -not $Out) { Write-Output 'EMU: 要給 -Out，測試包不放進安裝檔的資料夾'; exit 2 }
if (Test-Path (Join-Path $env:TEMP 'buddy_gaming.flag')) { Write-Output 'GAMING: 遊戲模式開著，先不編'; exit 3 }
$userTemp = $env:TEMP
# 編譯固定在低優先權。只設一次不夠：有的程式會自動調優先權，看到 java.exe 就一直設成「即時」，
# 所以把這個行程放進 Job Object，由 Windows 把它和它開的行程固定在 BelowNormal。別的 java 不受影響。設不成就不編。
Add-Type -TypeDefinition @'
using System; using System.ComponentModel; using System.Runtime.InteropServices;
public static class XlJob {
  [StructLayout(LayoutKind.Sequential)] struct Limits { public long ProcessTime, JobTime; public uint Flags; public UIntPtr MinSet, MaxSet; public uint Active; public UIntPtr Affinity; public uint Priority, Scheduling; }
  [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr security, string name);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool SetInformationJobObject(IntPtr job, int kind, ref Limits limits, int size);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
  [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
  public static void BelowNormal() {
    var limits = new Limits { Flags = 0x20, Priority = 0x4000 };  // JOB_OBJECT_LIMIT_PRIORITY_CLASS, BELOW_NORMAL_PRIORITY_CLASS
    IntPtr job = CreateJobObject(IntPtr.Zero, null);
    if (job == IntPtr.Zero || !SetInformationJobObject(job, 2, ref limits, Marshal.SizeOf(limits)) || !AssignProcessToJobObject(job, GetCurrentProcess())) throw new Win32Exception();
  }
}
'@ -ErrorAction Stop
try { [XlJob]::BelowNormal() } catch { Write-Output "PRIORITY: 不能把編譯固定在低優先權，先不編：$_"; exit 5 }
$app = Split-Path -Parent $PSScriptRoot
$t = Join-Path $Runtime 'apptools'
$jdkDir = Join-Path $t 'jdk17'; $ownJdk = Test-Path $jdkDir
if ($ownJdk) { $env:JAVA_HOME = (Get-ChildItem $jdkDir -Directory | Select-Object -First 1).FullName }
elseif (-not $env:JAVA_HOME) {
  $java = Get-Command java -ErrorAction SilentlyContinue
  if (-not $java) { Write-Output 'TOOLS: 找不到 JDK。裝 JDK 17，或設 JAVA_HOME'; exit 6 }
  $env:JAVA_HOME = Split-Path (Split-Path $java.Source)
}
$flutterDir = Join-Path $t 'flutter\flutter'; $ownFlutter = Test-Path $flutterDir
if (-not $ownFlutter) {
  $flutterDir = $env:FLUTTER_ROOT
  if (-not $flutterDir) { $flutterDir = Get-Command flutter -ErrorAction SilentlyContinue | ForEach-Object { Split-Path (Split-Path $_.Source) } }
  if (-not $flutterDir) { Write-Output 'TOOLS: 找不到 Flutter。裝好放進 PATH，或設 FLUTTER_ROOT'; exit 6 }
}
$ndkDir = Join-Path $t 'ndk\android-ndk-r28c'; $ownNdk = Test-Path $ndkDir
if (-not $env:ANDROID_HOME) { $env:ANDROID_HOME = Join-Path $env:LOCALAPPDATA 'Android\Sdk' }
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
# 用系統的 Flutter 時，已經設好的 Gradle、套件快取也照用。
if ($ownFlutter -or -not $env:GRADLE_USER_HOME) { $env:GRADLE_USER_HOME = Join-Path $t 'gradle-home' }
$ownPub = $ownFlutter -or -not $env:PUB_CACHE
if ($ownPub) { $env:PUB_CACHE = Join-Path $t 'pub-cache' }
New-Item -ItemType Directory -Force $env:GRADLE_USER_HOME, $env:PUB_CACHE, (Join-Path $t 'tmp') -ErrorAction Stop | Out-Null
$env:ANDROID_USER_HOME = Join-Path $t 'home\.android'
$env:APPDATA = Join-Path $t 'appdata\roaming'
$env:LOCALAPPDATA = Join-Path $t 'appdata\local'
$env:FLUTTER_SUPPRESS_ANALYTICS = 'true'; $env:CI = 'true'
$env:GIT_CONFIG_COUNT = '1'; $env:GIT_CONFIG_KEY_0 = 'safe.directory'; $env:GIT_CONFIG_VALUE_0 = '*'
# Flutter 的 Gradle 外掛用 Latin-1 讀 local.properties，Dart 的 gen_snapshot 也開不了中文路徑的檔，所以工具、
# NDK、專案都走英文路徑的資料夾連結。結束時只拿掉連結（非遞迴刪除），不會動到裡面的檔案。
# 同名的真資料夾還在就停下來：不停的話 Gradle 會把整個快取重新下載一份。
$links = [ordered]@{}
function Add-Link([string]$Name, [string]$Target) {
  $path = Join-Path $userTemp $Name
  if (Test-Path $path) {
    if (-not ((Get-Item $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw "$path 不是資料夾連結，先移走再編" }
    [IO.Directory]::Delete($path)
  }
  New-Item -ItemType Junction -Path $path -Target $Target -ErrorAction Stop | Out-Null
  $links[$Name] = $path
  $path
}
# 這次編譯自己開的 java：執行檔在 apptools 的 JDK 裡，而且是這個行程的子孫，或是這次開始之後才有的 Gradle 行程。別的 java 不碰。
$ownJava = {
  param([int]$Root, [string]$Jdk, [datetime]$Since)
  $all = @{}; Get-CimInstance Win32_Process | ForEach-Object { $all[[int]$_.ProcessId] = $_ }
  foreach ($p in $all.Values) {
    if ($p.Name -ne 'java.exe' -or -not $p.CommandLine -or $p.CommandLine.IndexOf($Jdk, [StringComparison]::OrdinalIgnoreCase) -lt 0) { continue }
    if ($p.CreationDate -lt $Since) { continue }
    $mine = $p.CommandLine -match 'org\.gradle\.|gradle-daemon|GradleWorkerMain'
    for ($at = $p; -not $mine -and $at; $at = $all[[int]$at.ParentProcessId]) { if ([int]$at.ProcessId -eq $Root) { $mine = $true }; if ([int]$at.ParentProcessId -eq [int]$at.ProcessId) { break } }
    if ($mine) { [int]$p.ProcessId }
  }
}
$since = Get-Date
function Stop-Gradle {
  $gradlew = Join-Path $app 'android\gradlew.bat'
  if ($Task -in 'apk', 'emu', 'ktest' -and (Test-Path $gradlew)) { Set-Location (Join-Path $appLink 'android'); & $gradlew --stop --priority low | Select-Object -Last 1; Set-Location $app }
}
function Remove-Links {
  # Gradle 的背景行程收尾時還會寫快取，等它結束再拿掉連結，不然它會在那裡建一個真的資料夾。等 60 秒還在就停掉自己的。
  for ($i = 0; $i -lt 60 -and $ownJdk -and @(& $ownJava $PID $jdkDir $since).Count; $i++) { Start-Sleep -Seconds 1 }
  # 系統的 JDK 可能有別人在用，分不出是不是自己的，不強制停。
  if ($ownJdk) { foreach ($id in @(& $ownJava $PID $jdkDir $since)) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue; Write-Output "STOPPED java $id"; Start-Sleep -Seconds 1 } }
  foreach ($path in $links.Values) { if (Test-Path $path) { [IO.Directory]::Delete($path) } }
}
$flutter = Join-Path (Add-Link 'xl-flutter-sdk' $flutterDir) 'bin\flutter.bat'
$env:TEMP = Add-Link 'xl-build-tmp' (Join-Path $t 'tmp'); $env:TMP = $env:TEMP
if ($ownNdk) { $env:XL_NDK = Add-Link 'xl-ndk' $ndkDir }
$toolLink = Add-Link 'xl-tools' $t
# 套件也走連結：gpt_markdown 帶來的著色器要編，impellerc 讀到中文路徑會直接當掉。
if ($ownPub) { $env:PUB_CACHE = Join-Path $toolLink 'pub-cache' }
$appLink = Add-Link 'xl-app-src' $app
# 角色圖不進 repo（見 assets/characters/README.txt），編譯前從 runtime 複製。沒有圖也能編，頭像會畫名稱第一個字。
$art = Join-Path $Runtime 'app1\characters'
if (Test-Path $art) {
  Get-ChildItem $art -Directory | ForEach-Object {
    $to = Join-Path $app "assets\characters\$($_.Name)"
    if (Test-Path $to) { Copy-Item (Join-Path $_.FullName '*.png') $to -Force }
  }
}
# 像素小寵物也一樣（見 assets/pets/whale-girl/README.txt）。
$pets = Join-Path $Runtime 'app1\pets'
if (Test-Path $pets) {
  Get-ChildItem $pets -Directory | ForEach-Object {
    $to = Join-Path $app "assets\pets\$($_.Name)"
    if (Test-Path $to) { Copy-Item (Join-Path $_.FullName '*') $to -Include '*.png', 'pack.json' -Force }
  }
}
# TA的 Live2D 角色包也不進 repo（見 assets/companion/pack/README.txt）。檔名有中文和空白，改成編號，pack.json 記原本的路徑。
# 沒有也能編，房間會改顯示頭像。
$pack = Join-Path $Runtime 'app1\companion\pack'
$packTo = Join-Path $app 'assets\companion\pack'
Get-ChildItem $packTo -File | Where-Object { $_.Name -eq 'pack.json' -or $_.Extension -eq '.bin' } | Remove-Item -Force
if (Test-Path $pack) {
  $names = [ordered]@{}; $root = (Resolve-Path $pack).Path.TrimEnd('\') + '\'
  Get-ChildItem $pack -Recurse -File | Sort-Object FullName | ForEach-Object {
    $as = '{0:d2}.bin' -f $names.Count
    Copy-Item -LiteralPath $_.FullName (Join-Path $packTo $as)
    $names[$_.FullName.Substring($root.Length).Replace('\', '/')] = $as
  }
  [IO.File]::WriteAllText((Join-Path $packTo 'pack.json'), ($names | ConvertTo-Json))
}
function Get-SdkPackages { (Get-ChildItem $env:ANDROID_HOME -Directory | ForEach-Object { $n = $_.Name; Get-ChildItem $_.FullName -Directory | ForEach-Object { "$n\$($_.Name)" } }) -join ';' }
$sdkBefore = Get-SdkPackages
$code = 1
$sw = [Diagnostics.Stopwatch]::StartNew()
try {
  Set-Location $appLink
  if ($Task -eq 'pubget') { & $flutter pub get; $code = $LASTEXITCODE; return }
  if ($Task -eq 'analyze') { & $flutter analyze; $code = $LASTEXITCODE; return }
  if ($Task -eq 'shots') {
    $env:XL_SHOTS = if ($Out) { $Out } else { Join-Path $Runtime 'app1\shots' }; New-Item -ItemType Directory -Force $env:XL_SHOTS | Out-Null
    & $flutter test $(Get-ChildItem test -Filter '*shots_test.dart' | ForEach-Object { "test/$($_.Name)" }) $(if ($Only) { '--name', ($Only -join '|') }); $code = $LASTEXITCODE; return
  }
  if ($Task -eq 'test') { & $flutter test $Only; $code = $LASTEXITCODE; return }
  if (-not $env:XL_KEYSTORE) {
    $env:XL_KEYSTORE = Join-Path $Runtime 'appkeys\buddy-app.p12'
    $sec = ConvertTo-SecureString ([IO.File]::ReadAllText((Join-Path $Runtime 'appkeys\buddy-app.pw.dpapi')).Trim())
    $env:XL_KEYSTORE_PASSWORD = (New-Object Net.NetworkCredential('', $sec)).Password
  }
  if ($Task -eq 'ktest') {
    # 測試行程的類別路徑也讀不了中文。Robolectric 的 Android 檔放 runtime 底下；XL_PAIR_FILE 有設就連假伺服器跑整個流程。
    $viaLink = if ($env:GRADLE_USER_HOME -eq (Join-Path $t 'gradle-home')) { Join-Path $toolLink 'gradle-home' } else { $env:GRADLE_USER_HOME }
    New-Item -ItemType Directory -Force (Join-Path $t 'home') | Out-Null
    $env:XL_TEST_HOME = Join-Path $toolLink 'home'
    # gradlew 不在 repo，由 Flutter 產生；新的工作樹還沒編過安裝檔時先叫它產生。
    if (-not (Test-Path (Join-Path $app 'android\gradlew.bat'))) { & $flutter build apk --config-only }
    Set-Location (Join-Path $appLink 'android')
    # Gradle 自己的建置檔反過來：快取走連結就編不過（找不到 plugins、file）。先用真的路徑編好放進快取，測試再走連結。
    & .\gradlew.bat ':app:help' '--quiet' '--console=plain' '--priority' 'low' '--max-workers' '4'
    if ($LASTEXITCODE -ne 0) { $code = $LASTEXITCODE; return }
    $env:GRADLE_USER_HOME = $viaLink
    & .\gradlew.bat ':app:testDebugUnitTest' $($Only | ForEach-Object { '--tests', "*$_" }) '--console=plain' '--priority' 'low' '--max-workers' '4'
    $code = $LASTEXITCODE; return
  }
  # 名字給 Dart 那邊的走檔案，有 & 或引號也不會被命令列吃掉。
  $named = @()
  if ($env:XL_APP_NAME) {
    $nameFile = Join-Path $env:TEMP 'xl-app-name.json'
    [IO.File]::WriteAllText($nameFile, (@{ XL_APP_NAME = $env:XL_APP_NAME.Trim() } | ConvertTo-Json))
    $named = @("--dart-define-from-file=$nameFile")
  }
  if ($Task -eq 'emu') { $env:XL_EMULATOR = '1'; & $flutter build apk --release --target-platform android-x64 --target $Entry $named }
  else { & $flutter build apk --release --target-platform android-arm64 $named }
  $code = $LASTEXITCODE
} finally {
  $env:XL_KEYSTORE_PASSWORD = $null
  Set-Location $app
  Stop-Gradle
  Remove-Links
  if ((Get-SdkPackages) -ne $sdkBefore) { Write-Output 'SDK_CHANGED: 這次編譯動到 SDK 資料夾，要查是誰下載的'; $code = 4 }
  if ($Task -notin 'apk', 'emu') { Write-Output ("TASK {0} exit={1} seconds={2:n0}" -f $Task, $code, $sw.Elapsed.TotalSeconds); exit $code }
}
Write-Output ("BUILD exit={0} seconds={1:n0}" -f $code, $sw.Elapsed.TotalSeconds)
if ($code -ne 0) { exit $code }
$apk = Join-Path $app 'build\app\outputs\flutter-apk\app-release.apk'
$ver = ((Select-String -Path (Join-Path $app 'pubspec.yaml') -Pattern '^version:\s*(\S+)').Matches[0].Groups[1].Value) -replace '\+','-'
if (-not $Out) { $Out = Join-Path $Runtime 'app1' }
New-Item -ItemType Directory -Force $Out -ErrorAction Stop | Out-Null
$dst = Join-Path $Out $(if ($Task -eq 'emu') { "emulator-only-$([IO.Path]::GetFileNameWithoutExtension($Entry)).apk" } else { "buddy-$ver.apk" })
Copy-Item $apk $dst -Force -ErrorAction Stop  # 複製不到就停，不要讓人拿到上次的舊包
$h = (Get-FileHash $dst -Algorithm SHA256).Hash.ToLower()
Write-Output ("APK {0} bytes={1} sha256={2}" -f $dst, (Get-Item $dst).Length, $h)
