// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/theme/app_icons.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: imports and Traditional Chinese comments only.
import 'dsh_glyphs.dart';

/// 圖示詞彙:**Phosphor Regular**(1.5 描邊、圓端、幾何),選中 / 點亮 / 開啟態用同一
/// 骨架的 **Fill**。規範見 DSH Go docs/design/polish-guide.md §1。
///
/// - 按**角色**命名,不按圖形命名:同一個圖形可以擔幾個角色(`regenerate` 和 `refresh`
///   都是順時針箭頭),一個角色只有一個圖形。業務程式碼只寫 `AppIcons.xxx`,不寫
///   `Icons.*`,也不寫 `DshGlyphs.*`。換圖形改這裡一行;換整套只重生成 [DshGlyphs]。
/// - 字形來自自建子集字型 `assets/fonts/DshIcons.ttf`。Phosphor 在網格里留白比
///   Material 多,字型裡已統一放大 10%,所以同一個 `size:` 和 Material 圖示占同樣
///   的格子、同樣的視覺大小。顏色和尺寸走 `IconTheme` / `DshColors`。
/// - 新增角色:在下面加一行 `static const foo = DshGlyphs.barBaz;`(Phosphor 名的
///   駝峰,`…Fill` 取 Fill),然後在 `app/` 下執行 `python3 tool/make_icon_font.py`。
abstract final class AppIcons {
  // ── 導航與外殼 ──────────────────────────────────────────────
  static const back = DshGlyphs.arrowLeft;
  static const forward = DshGlyphs.arrowRight;
  static const close = DshGlyphs.x;
  static const menu = DshGlyphs.list;
  static const more = DshGlyphs.dotsThree;

  /// 系統「⋮」選單(只在引導裡指給使用者看)。
  static const moreVertical = DshGlyphs.dotsThreeVertical;

  /// 行尾「進入」、麵包屑分隔。
  static const disclosure = DshGlyphs.caretRight;
  static const expand = DshGlyphs.caretDown;
  static const collapse = DshGlyphs.caretUp;

  /// 可切換的選擇器:主機、工作區、餘額。
  static const dropdown = DshGlyphs.caretUpDown;
  static const openExternal = DshGlyphs.arrowSquareOut;

  /// 圖表、函式圖、表格放到全屏看。
  static const fullscreen = DshGlyphs.scan;
  static const openLink = DshGlyphs.arrowUpRight;
  static const openWith = DshGlyphs.dotsNine;
  static const allFeatures = DshGlyphs.dotsNine;
  static const browser = DshGlyphs.browser;
  static const scrollToBottom = DshGlyphs.arrowDown;
  static const scrollToTop = DshGlyphs.arrowUp;
  static const sidebar = DshGlyphs.sidebarSimpleRight;
  static const dragHandle = DshGlyphs.dotsSixVertical;
  static const swap = DshGlyphs.arrowsLeftRight;

  /// 終端方向鍵、補全面板裡的回車提示。
  static const keyUp = DshGlyphs.caretUp;
  static const keyDown = DshGlyphs.caretDown;
  static const keyLeft = DshGlyphs.caretLeft;
  static const keyRight = DshGlyphs.caretRight;
  static const enterKey = DshGlyphs.arrowElbowDownLeft;

  /// 翻頁(外掛輪播):上一頁 / 下一頁。上一頁在從右往左的語言裡要映象著畫。
  static const pagePrevious = DshGlyphs.caretLeft;
  static const pageNext = DshGlyphs.caretRight;

  // ── 輸入框 ──────────────────────────────────────────────────
  static const send = DshGlyphs.arrowUp;

  /// 輸入框圓鍵裡的停止(生成、語音):實心方塊。
  static const stopGenerating = DshGlyphs.stopFill;
  static const voice = DshGlyphs.microphone;

  /// 插話:本輪中途送進去。
  static const steer = DshGlyphs.arrowElbowDownRight;

  /// 排隊:本輪結束後傳送。
  static const queued = DshGlyphs.clock;

  /// 打斷:停掉本輪再發。
  static const interrupt = DshGlyphs.stopCircle;
  static const camera = DshGlyphs.camera;
  static const gallery = DshGlyphs.images;
  static const files = DshGlyphs.folderOpen;
  static const addImage = DshGlyphs.image;

  /// 「傳檔案到電腦」 (Remote workspace upload).
  static const uploadToHost = DshGlyphs.boxArrowUp;

  // ── 訊息操作 ────────────────────────────────────────────────
  static const copy = DshGlyphs.copy;
  static const quote = DshGlyphs.quotes;
  static const share = DshGlyphs.export;
  static const qrCode = DshGlyphs.qrCode;
  static const shareImage = DshGlyphs.image;

  /// 分享面板的另兩個去向:檔案、文字。
  static const shareFile = DshGlyphs.fileText;
  static const shareText = DshGlyphs.textAlignLeft;

  /// 剛生成的連結上的「停止分享」。
  static const stopSharing = DshGlyphs.linkBreak;

  /// 分享出去的內容已隱藏金鑰和個人路徑。
  static const redacted = DshGlyphs.shieldCheck;

  static const selectText = DshGlyphs.textT;
  static const fork = DshGlyphs.gitFork;
  static const regenerate = DshGlyphs.arrowClockwise;
  static const edit = DshGlyphs.pencilSimple;
  static const reply = DshGlyphs.arrowBendUpLeft;

  /// 程式碼、diff 的自動換行開關。
  static const wrapLines = DshGlyphs.textWrap;
  static const save = DshGlyphs.downloadSimple;
  static const preview = DshGlyphs.eye;

  /// An SVG preview's backdrop: light, dark, checkered.
  static const previewBackdrop = DshGlyphs.circleHalf;
  static const skipBack = DshGlyphs.arrowCounterClockwise;
  static const skipForward = DshGlyphs.arrowClockwise;

  /// 操作完成的回執:已複製、已儲存。
  static const done = DshGlyphs.check;

  // ── 通用操作 ────────────────────────────────────────────────
  static const add = DshGlyphs.plus;

  /// 輸入框尾部的「新增這一項」。
  static const addEntry = DshGlyphs.plusCircleFill;
  static const increment = DshGlyphs.plus;
  static const decrement = DshGlyphs.minus;
  static const remove = DshGlyphs.minusCircle;
  static const rename = DshGlyphs.pencilSimpleLine;
  static const delete = DshGlyphs.trash;

  /// 檔案已被刪掉的佔位。
  static const deleted = DshGlyphs.trash;

  /// 清空輸入框。
  static const clear = DshGlyphs.xCircleFill;
  static const clearAll = DshGlyphs.broom;
  static const paste = DshGlyphs.clipboard;
  static const download = DshGlyphs.downloadSimple;
  static const refresh = DshGlyphs.arrowClockwise;
  static const retry = DshGlyphs.arrowClockwise;
  static const restart = DshGlyphs.arrowCounterClockwise;
  static const search = DshGlyphs.magnifyingGlass;
  static const configure = DshGlyphs.slidersHorizontal;
  static const settings = DshGlyphs.gearSix;
  static const link = DshGlyphs.link;
  static const showSecret = DshGlyphs.eye;
  static const hideSecret = DshGlyphs.eyeSlash;
  static const newChat = DshGlyphs.notePencil;
  static const newFolder = DshGlyphs.folderPlus;
  static const newPost = DshGlyphs.notePencil;
  static const moveToFolder = DshGlyphs.folderArrowRight;
  static const multiSelect = DshGlyphs.checkCircle;
  static const archive = DshGlyphs.archive;
  static const unarchive = DshGlyphs.boxArrowUp;
  static const exportLog = DshGlyphs.archive;
  static const pin = DshGlyphs.pushPin;
  static const pinActive = DshGlyphs.pushPinFill;
  static const logout = DshGlyphs.signOut;
  static const power = DshGlyphs.power;

  /// 行、膠囊裡的啟動 / 暫停 / 停止:和別的操作一樣用描邊。
  static const play = DshGlyphs.play;
  static const pause = DshGlyphs.pause;
  static const stop = DshGlyphs.stop;

  /// 回放的播放鍵:媒體控制元件按慣例用實心。
  static const mediaPlay = DshGlyphs.playFill;
  static const mediaPause = DshGlyphs.pauseFill;

  /// 回放播完後從頭再放。
  static const replay = DshGlyphs.arrowCounterClockwise;

  /// 回放頁的「全文」。
  static const fullText = DshGlyphs.article;
  static const enterPath = DshGlyphs.cursorText;
  static const viewConfig = DshGlyphs.fileText;

  /// 拿一條要在終端裡跑的命令。
  static const command = DshGlyphs.terminalWindow;
  static const fetchModels = DshGlyphs.cloudArrowDown;
  static const testConnection = DshGlyphs.broadcast;
  static const markAllRead = DshGlyphs.checks;
  static const manageFolders = DshGlyphs.arrowsDownUp;

  /// /compact:壓縮上下文。
  static const compact = DshGlyphs.arrowsInLineVertical;

  /// 完成後把思考與工具呼叫收成一行。
  static const foldTurns = DshGlyphs.arrowsInLineVertical;

  // ── 選擇與開關(選中 / 開啟態用 Fill)──────────────────────
  /// 列表裡當前選中的那一項。
  static const selected = DshGlyphs.check;
  static const allowed = DshGlyphs.check;
  static const radioOn = DshGlyphs.checkCircleFill;
  static const radioOff = DshGlyphs.circle;
  static const checkboxOn = DshGlyphs.checkSquareFill;
  static const checkboxOff = DshGlyphs.square;
  static const isDefault = DshGlyphs.checkCircleFill;
  static const setDefault = DshGlyphs.checkCircle;
  static const favorite = DshGlyphs.star;
  static const favoriteActive = DshGlyphs.starFill;
  static const bookmark = DshGlyphs.bookmarkSimple;
  static const bookmarkActive = DshGlyphs.bookmarkSimpleFill;
  static const postLike = DshGlyphs.heart;
  static const postLikeActive = DshGlyphs.heartFill;
  static const notifications = DshGlyphs.bell;
  static const notificationsOn = DshGlyphs.bellFill;
  static const notificationsOff = DshGlyphs.bellSlash;

  // ── 狀態 ────────────────────────────────────────────────────
  static const success = DshGlyphs.checkCircleFill;
  static const completed = DshGlyphs.checkCircle;
  static const error = DshGlyphs.warningCircle;
  static const warning = DshGlyphs.warning;
  static const info = DshGlyphs.info;
  static const question = DshGlyphs.question;
  static const attention = DshGlyphs.exclamationMark;
  static const caution = DshGlyphs.warningOctagon;

  /// 工具呼叫等的失敗叉(配危險色)。
  static const failed = DshGlyphs.x;
  static const stopped = DshGlyphs.stopCircle;
  static const paused = DshGlyphs.pauseCircle;
  static const blocked = DshGlyphs.prohibit;
  static const pending = DshGlyphs.circle;
  static const inProgress = DshGlyphs.radioButton;
  static const stepFailed = DshGlyphs.xCircleFill;
  static const stepSkipped = DshGlyphs.minusCircle;
  static const loading = DshGlyphs.hourglass;
  static const waiting = DshGlyphs.hourglassHigh;
  static const expired = DshGlyphs.timer;
  static const running = DshGlyphs.lightning;
  static const cannotDisplay = DshGlyphs.prohibit;
  static const empty = DshGlyphs.tray;
  static const toConfirm = DshGlyphs.checkCircle;
  static const allRead = DshGlyphs.checks;
  static const outputLimit = DshGlyphs.textAlignLeft;
  static const imageBroken = DshGlyphs.imageBroken;
  static const noResults = DshGlyphs.magnifyingGlassX;
  static const noMatches = DshGlyphs.funnelX;
  static const noFolder = DshGlyphs.folderSlash;

  /// 主機或版本不支援這項能力。
  static const unsupported = DshGlyphs.puzzlePieceSlash;
  static const taskBlocked = DshGlyphs.lockSimple;

  // ── 連線、主機與引擎 ────────────────────────────────────────
  static const offline = DshGlyphs.cloudSlash;
  static const disconnected = DshGlyphs.linkBreak;
  static const reconnecting = DshGlyphs.arrowsClockwise;
  static const engine = DshGlyphs.cpu;
  static const engineStarting = DshGlyphs.lightning;
  static const autoSwitch = DshGlyphs.arrowsClockwise;
  static const cloud = DshGlyphs.cloud;
  static const computer = DshGlyphs.laptop;
  static const thisPhone = DshGlyphs.deviceMobile;
  static const sshHost = DshGlyphs.terminalWindow;
  static const remoteHost = DshGlyphs.devices;
  static const remoteHosts = DshGlyphs.devices;

  /// How a paired device is reached: the same network, straight across, through a relay.
  static const pathLan = DshGlyphs.broadcast;
  static const pathDirect = DshGlyphs.link;
  static const pathRelay = DshGlyphs.cloud;
  static const webConsole = DshGlyphs.globe;
  static const checkUpdate = DshGlyphs.arrowCircleUp;
  static const autoUpdate = DshGlyphs.clockClockwise;

  // ── 安全與許可權 ──────────────────────────────────────────────
  static const lock = DshGlyphs.lockSimple;
  static const lockActive = DshGlyphs.lockSimpleFill;
  static const unlock = DshGlyphs.lockSimpleOpen;

  /// 憑據只留在本機。
  static const localOnly = DshGlyphs.lockKey;
  static const approval = DshGlyphs.shieldWarning;
  static const securityWarning = DshGlyphs.shieldWarning;
  static const permissions = DshGlyphs.shield;
  static const safeMode = DshGlyphs.shieldPlus;
  static const verified = DshGlyphs.shieldCheck;
  static const fingerprint = DshGlyphs.fingerprint;
  static const apiKey = DshGlyphs.key;
  static const noApiKey = DshGlyphs.keySlash;
  static const autoApprove = DshGlyphs.checks;

  // ── 檔案與內容 ──────────────────────────────────────────────
  static const folder = DshGlyphs.folder;

  /// 帶分組色的實心資料夾(抽屜資料夾、檔案列表)。
  static const folderMark = DshGlyphs.folderFill;
  static const folderOpen = DshGlyphs.folderOpen;
  static const workspace = DshGlyphs.folder;
  static const workspaceGroup = DshGlyphs.folders;
  static const defaultFolder = DshGlyphs.folderStar;
  static const sharedStorage = DshGlyphs.folderUser;
  static const home = DshGlyphs.house;
  static const phoneStorage = DshGlyphs.deviceMobile;
  static const downloads = DshGlyphs.downloadSimple;
  static const document = DshGlyphs.fileText;
  static const instructions = DshGlyphs.fileText;
  static const file = DshGlyphs.file;
  static const fileNew = DshGlyphs.filePlus;
  static const diff = DshGlyphs.gitDiff;

  /// 工作區分支的 PR（側欄資訊）：開著、草稿、已關閉用它，靠顏色分；已合併用
  /// [pullRequestMerged]。
  static const pullRequest = DshGlyphs.gitPullRequest;
  static const pullRequestMerged = DshGlyphs.gitMerge;
  static const pdf = DshGlyphs.filePdf;
  static const image = DshGlyphs.image;
  static const videoFile = DshGlyphs.fileVideo;
  static const video = DshGlyphs.filmStrip;
  static const audioFile = DshGlyphs.fileAudio;
  static const audio = DshGlyphs.musicNote;
  static const zip = DshGlyphs.fileZip;
  static const slides = DshGlyphs.slideshow;
  static const spreadsheet = DshGlyphs.table;
  static const article = DshGlyphs.article;
  static const plainText = DshGlyphs.textAlignLeft;
  static const summary = DshGlyphs.textAlignLeft;
  static const code = DshGlyphs.code;
  static const diagram = DshGlyphs.graph;
  static const artifacts = DshGlyphs.package;
  static const shareBundle = DshGlyphs.package;

  /// 檔案還在生成。
  static const generating = DshGlyphs.sparkle;

  // ── 影象與影片生成(DSH Go docs/design/media-generation.md)──────────────
  /// ＋ 面板的「生成」磁貼、設定 › 影象與影片。
  static const generateMedia = DshGlyphs.magicWand;

  /// 模式膠囊、引數彈層:影象 / 影片。
  static const generateImage = DshGlyphs.image;
  static const generateVideo = DshGlyphs.filmStrip;

  /// 檢視器:「詳情」。
  static const mediaDetails = DshGlyphs.info;

  /// 檢視器:變體、編輯、放大。
  static const mediaVary = DshGlyphs.stack;
  static const mediaEdit = DshGlyphs.pencilSimple;
  static const mediaUpscale = DshGlyphs.arrowsInLineVertical;

  /// 許可權膠囊:比工作區內修改更寬鬆。
  static const permissionRisky = DshGlyphs.warning;
  static const web = DshGlyphs.globe;
  static const readText = DshGlyphs.note;

  // ── 功能 ────────────────────────────────────────────────────
  static const terminal = DshGlyphs.terminalWindow;
  static const plugin = DshGlyphs.puzzlePiece;
  static const pluginInventory = DshGlyphs.listBullets;
  static const skill = DshGlyphs.bookOpen;
  static const model = DshGlyphs.cpu;
  static const providers = DshGlyphs.sparkle;

  /// 模型列表裡的一個模型。
  static const modelItem = DshGlyphs.cpu;
  static const subagents = DshGlyphs.treeStructure;
  static const workflow = DshGlyphs.flowArrow;
  static const todo = DshGlyphs.listChecks;
  /// DSH 0.3 時間線: the agent's task tree for a long task (dock bar, sheet).
  static const timeline = DshGlyphs.treeStructure;
  static const goal = DshGlyphs.flag;

  /// 創意工坊: the place itself, and reporting an item there (ui/workshop).
  static const workshop = DshGlyphs.package;
  static const report = DshGlyphs.flag;
  /// 在地圖打開。
  static const map = DshGlyphs.mapTrifold;
  static const plan = DshGlyphs.mapTrifold;
  static const planMode = DshGlyphs.mapTrifold;
  static const jobs = DshGlyphs.clipboardText;
  static const automation = DshGlyphs.alarm;
  static const recurring = DshGlyphs.repeat;
  static const scheduled = DshGlyphs.clock;
  static const time = DshGlyphs.clock;
  static const timeZone = DshGlyphs.globe;
  static const commandTimeout = DshGlyphs.timer;
  static const agentLoop = DshGlyphs.arrowsClockwise;
  static const webSearch = DshGlyphs.globeHemisphereWest;
  static const webApp = DshGlyphs.globe;

  /// 酒館設定 › 省電渲染.
  static const lowPower = DshGlyphs.batteryPlus;
  static const mention = DshGlyphs.at;
  static const translate = DshGlyphs.translate;
  static const history = DshGlyphs.clockCounterClockwise;
  static const sessionDetails = DshGlyphs.chartLineUp;
  static const trajectory = DshGlyphs.path;
  static const diagnostics = DshGlyphs.stethoscope;
  static const cordis = DshGlyphs.squaresFour;

  /// Bot 發來的可互動面板。
  static const panel = DshGlyphs.squaresFour;
  static const feedback = DshGlyphs.chatCenteredDots;
  static const tool = DshGlyphs.wrench;
  static const tip = DshGlyphs.lightbulb;

  /// 夥伴小屋: she now and then asks you to rest with her (companion_page.dart).
  static const companionInvite = DshGlyphs.chatTeardropText;

  /// 夥伴小屋: her words read aloud (companion_voice.dart). Not the microphone: that is the person's voice.
  static const companionVoice = DshGlyphs.musicNote;

  /// 朗讀: a reply read aloud (speech/read_aloud.dart); also the loudspeaker during a call.
  static const readAloud = DshGlyphs.speakerHigh;

  /// 語音通話: start a call with the conversation (speech/call/).
  static const call = DshGlyphs.phone;

  /// 語音通話: hang up.
  static const hangUp = DshGlyphs.phoneDisconnect;

  /// 語音通話: the call's captions in full (as 回放's 全文).
  static const callTranscript = DshGlyphs.article;

  /// 語音通話: the microphone is muted.
  static const micMuted = DshGlyphs.microphoneSlash;

  /// 語音通話: the voice plays at the ear (earpiece), not on the loudspeaker.
  static const earpiece = DshGlyphs.ear;

  /// 「問 AI」: a question about the app for the agent (ui/common/ask_ai.dart).
  static const askAi = DshGlyphs.sparkle;

  /// 「給 dsh-go 點個 star」: the project on GitHub (ui/star/).
  static const starProject = DshGlyphs.star;

  /// 鯨嶼: the little cabin a stargazer owns (ui/whale_island/).
  static const whaleIsland = DshGlyphs.house;

  /// 夥伴小屋's 門廊: neighbors, their companions' visits, her outfit card (ui/companion/social/).
  static const porch = DshGlyphs.doorOpen;
  static const porchActive = DshGlyphs.doorOpenFill;

  /// 門廊: the postcards neighbors' companions left.
  static const postcards = DshGlyphs.envelopeOpen;
  static const important = DshGlyphs.sealWarning;
  static const theme = DshGlyphs.palette;
  static const textSize = DshGlyphs.textAa;
  static const phoneLayout = DshGlyphs.deviceMobile;
  static const account = DshGlyphs.userCircle;
  static const profile = DshGlyphs.user;
  static const avatar = DshGlyphs.userFill;
  static const balance = DshGlyphs.wallet;
  static const shareConfig = DshGlyphs.export;
  static const chart = DshGlyphs.chartBar;

  /// 設定 › 寵物.
  static const pet = DshGlyphs.smiley;

  /// 精簡模式's 夥伴小屋 (the mode keeps [pet]).
  static const companionRoom = DshGlyphs.heart;

  /// 精簡模式: what is put away, swept aside.
  static const slimMode = DshGlyphs.broom;

  /// 模式 › 酒館 (role play).
  static const tavern = DshGlyphs.bookOpen;
  static const lorebook = DshGlyphs.globe;
  static const textSpeed = DshGlyphs.cursorText;
  static const tavernContext = DshGlyphs.clockCounterClockwise;
  static const tavernReplyLength = DshGlyphs.textAlignLeft;
  static const tavernTemperature = DshGlyphs.slidersHorizontal;

  /// The drawer's key to 模式.
  static const modes = DshGlyphs.stack;

  /// 設定 › 隱私與分享.
  static const privacy = DshGlyphs.lockKey;

  // ── 手機操控 ────────────────────────────────────────────────
  static const phoneControl = DshGlyphs.handTap;
  static const readScreen = DshGlyphs.scan;
  static const askFirst = DshGlyphs.handPalm;
  static const askPerTask = DshGlyphs.circleHalf;
  static const noConfirm = DshGlyphs.lightning;
  static const appRules = DshGlyphs.listChecks;
  static const dndMode = DshGlyphs.stack;
  static const keepAlive = DshGlyphs.batteryPlus;
  static const operate = DshGlyphs.handPointing;
  static const alarmClock = DshGlyphs.alarm;
  static const returnToApp = DshGlyphs.arrowBendUpLeft;
  static const backgroundPrompt = DshGlyphs.bell;
  static const overlayOpacity = DshGlyphs.slidersHorizontal;
  static const overlayBall = DshGlyphs.radioButton;
  static const edgeGlow = DshGlyphs.sparkle;

  /// 用系統靈動島顯示: the island at the top of the screen.
  static const systemIsland = DshGlyphs.deviceMobile;

  /// 解除限制, its 「已解除限制」 tag, and its three rules.
  static const unlocks = DshGlyphs.lockSimpleOpen;
  static const unlockSystem = DshGlyphs.gearSix;
  static const unlockSecrets = DshGlyphs.key;
  static const unlockOwnApp = DshGlyphs.browser;

  /// 解除限制's confirmation page: what can go wrong, and the disclaimer.
  static const riskWarning = DshGlyphs.shieldWarning;

  // ── 系統許可權(首次啟動的「按功能開啟」與 設定 › 系統許可權)──────
  static const systemAccess = DshGlyphs.shieldCheck;
  static const fileAccess = DshGlyphs.folderUser;
  static const accessibility = DshGlyphs.scan;
  static const overlayPermission = DshGlyphs.stack;
  static const highPower = DshGlyphs.lightning;
  static const autostart = DshGlyphs.power;
  static const backgroundPopUp = DshGlyphs.boxArrowUp;

  // ── DS Bot 與群聊 ───────────────────────────────────────────
  static const bot = DshGlyphs.robot;
  static const groupChat = DshGlyphs.chats;
  static const newGroupChat = DshGlyphs.userPlus;
  static const addMember = DshGlyphs.userPlus;
  static const removeMember = DshGlyphs.userMinus;
  static const makeAdmin = DshGlyphs.crownSimple;
  static const team = DshGlyphs.usersThree;

  /// 蜂巢:各臺裝置上的 Agent 和它們之間的來往。
  static const hive = DshGlyphs.graph;
  static const conversations = DshGlyphs.chats;
  static const chat = DshGlyphs.chatCircle;
  static const announcement = DshGlyphs.megaphone;
  static const nameTag = DshGlyphs.identificationBadge;
  static const botRole = DshGlyphs.briefcase;
  static const color = DshGlyphs.palette;
  static const today = DshGlyphs.calendarDot;
  static const lastWeek = DshGlyphs.calendarDots;
  static const lastMonth = DshGlyphs.calendar;
  static const fullLog = DshGlyphs.receipt;
  static const working = DshGlyphs.hammer;
  static const presetStandard = DshGlyphs.wrench;
  static const presetMinimal = DshGlyphs.square;
  static const presetCordis = DshGlyphs.magicWand;
  static const presetPtc = DshGlyphs.cards;

  // ── 論壇與社群 ──────────────────────────────────────────────
  static const forum = DshGlyphs.chats;
  static const community = DshGlyphs.usersFour;
  static const newTopic = DshGlyphs.chatTeardropText;
  static const moved = DshGlyphs.folderArrowRight;
  static const invite = DshGlyphs.userPlus;
  static const reminder = DshGlyphs.alarm;
  static const reaction = DshGlyphs.smiley;
  static const badgeEarned = DshGlyphs.medal;
  static const poll = DshGlyphs.chartBar;
  static const playVideo = DshGlyphs.playCircle;
  static const mail = DshGlyphs.envelopeSimple;
  static const write = DshGlyphs.notePencil;

  /// 接著寫: the reply keeps talking (not an arrow, which reads as send).
  static const continueReply = DshGlyphs.chatCenteredDots;
  static const featured = DshGlyphs.sparkle;
  static const bug = DshGlyphs.bug;
  static const school = DshGlyphs.graduationCap;
  static const travel = DshGlyphs.suitcase;
  static const calendar = DshGlyphs.calendarBlank;

  /// 社群裡的外部渠道。
  static const wechat = DshGlyphs.chatCircleFill;
  static const qq = DshGlyphs.usersThreeFill;
  static const telegram = DshGlyphs.paperPlaneRight;
  static const discord = DshGlyphs.headset;
}
