// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/pet/PetOverlay.kt
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: windows, docking, tucking, dragging, the bubble,
// the wheel and the talk are its; when she shows, what she says and where it goes are this app's (XlLink), one overlay host only,
// no Live2D float, no microphone, no notification fallback.
package app.buddy.phone.pet

import android.animation.Animator
import android.animation.AnimatorListenerAdapter
import android.animation.ValueAnimator
import android.annotation.SuppressLint
import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.ComponentCallbacks
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.util.DisplayMetrics
import android.util.Log
import android.view.Choreographer
import android.view.Display
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.view.inputmethod.InputMethodManager
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.core.content.edit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import app.buddy.phone.Json
import app.buddy.phone.MainActivity
import app.buddy.phone.R
import app.buddy.phone.XlAlwaysOnService
import app.buddy.phone.XlAssistantService
import app.buddy.phone.XlLink
import app.buddy.phone.XlLinkPlugin
import app.buddy.phone.XlLooks
import app.buddy.phone.XlMessage
import app.buddy.phone.XlNotification
import app.buddy.phone.XlShot
import app.buddy.phone.gist
import java.io.File
import java.util.UUID
import java.util.concurrent.Executors
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.random.Random

/**
 * TA浮在別的 App 上：站在螢幕邊、說話的泡泡、長按的轉盤、旁邊的對話框。
 *
 * 話都從 [XlLink] 來、從 [XlLink] 走，和聊天頁是同一段；這裡不叫模型，也不替TA編話。只在主執行緒用。
 */
@SuppressLint("StaticFieldLeak")
class XlFloat internal constructor(private val app: Context, private val link: XlLink) : XlLink.Listener {
    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val worker by lazy { Executors.newSingleThreadExecutor { r -> Thread(r, "xl-pet").apply { isDaemon = true } } }
    private val prefs = app.getSharedPreferences("float", Context.MODE_PRIVATE)
    private val sprites = PetSprites(app) { "flutter_assets/$it" }
    private val power = app.getSystemService(PowerManager::class.java)
    private val keyguard = app.getSystemService(KeyguardManager::class.java)

    /** 他叫TA出來了（助理、截圖問）：沒開「浮在別的 App 上」也先出來，說完就收。 */
    private var called = false
    private var running = false
    private var capturing = false

    // ---- 視窗 ----
    private var windowContext: Context? = null
    private var wm: WindowManager? = null
    private var loaded: PetSprites.Loaded? = null
    private var loading = false
    private var petView: PetView? = null
    private var petParams: WindowManager.LayoutParams? = null
    private var systemShown = true
    private var dock = Dock(if (prefs.getString("side", null) == "left") Side.LEFT else Side.RIGHT, prefs.getFloat("y", Dock.DEFAULT.yFraction))
    private var petLift = 0
    private val tucking = CompanionTuck(TUCK_AFTER_MS)
    private val peeking = EdgePeek(main, canPeek = ::canPeek, onLook = ::edgePose, onMove = ::peekMove)
    private var lastCallAt = 0L
    private var leanAnim: ValueAnimator? = null
    private var slideAnim: ValueAnimator? = null
    private var dragStart: WindowPos? = null
    private var dropAt: WindowPos? = null
    private var dragging = false
    private var target: DismissTargetView? = null
    private var targetCenter: WindowPos? = null

    // ---- 動作 ----
    private val player = PetPlayer()
    private var stateKey: String? = null
    private var looping = false
    private var frame: Choreographer.FrameCallback? = null

    // ---- 泡泡 ----
    private var bubble: PetBubble? = null
    private var bubbleView: BubbleView? = null
    private var bubbleShown: PetBubble? = null
    private var bubbleParams: WindowManager.LayoutParams? = null
    private var bubbleCard: Pair<Int, Int>? = null
    private var bubbleFor: String? = null
    private var bubbleMove: ValueAnimator? = null
    private val bubbleOver = Runnable { bubble = null; evaluate() }

    // ---- 轉盤 ----
    private var menuView: PetMenuView? = null
    private var closingMenu: PetMenuView? = null
    private val menuOver = Runnable { dismissMenu(animated = true) }

    // ---- 對話框 ----
    private var talk: TalkView? = null
    private var talkParams: WindowManager.LayoutParams? = null
    private var talkPet: ScreenRect? = null
    private var talkKeyboard: Int? = null
    private var talkClosedAt = 0L
    private var draft = ""
    private var shot: File? = null
    private var pageText: String? = null
    private var wasTyping = false

    /** TA最後說的那則：比它新的才冒泡泡。null 是還沒看過。 */
    private var last: String? = null
    private var reading: Job? = null
    private val touch = FloatTouch(::tellTouch, { run, ms -> main.postDelayed(run, ms) }, main::removeCallbacks, id = { UUID.randomUUID().toString() })
    private val poll = Runnable { evaluate() }

    private val screen = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = evaluate()
    }
    private val changes = object : ComponentCallbacks {
        private var before = Configuration(app.resources.configuration)

        override fun onConfigurationChanged(config: Configuration) {
            val diff = config.diff(before)
            before = Configuration(config)
            // 轉了方向、改了字大小或明暗：照新的重新放一次。
            if (diff and (android.content.pm.ActivityInfo.CONFIG_ORIENTATION or android.content.pm.ActivityInfo.CONFIG_SCREEN_SIZE or
                    android.content.pm.ActivityInfo.CONFIG_DENSITY or android.content.pm.ActivityInfo.CONFIG_FONT_SCALE or
                    android.content.pm.ActivityInfo.CONFIG_UI_MODE) == 0) return
            if (diff and android.content.pm.ActivityInfo.CONFIG_DENSITY != 0) loaded = null
            removeWindows()
            windowContext = null
            evaluate()
        }

        @Deprecated("系統的舊介面")
        override fun onLowMemory() { loaded?.release() }
    }

    // ---- 開和關 ----

    private fun start() {
        if (running) return
        running = true
        link.listeners.add(this)
        ContextCompat.registerReceiver(app, screen, IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_SCREEN_ON)
            addAction(Intent.ACTION_USER_PRESENT)
        }, ContextCompat.RECEIVER_NOT_EXPORTED)
        app.registerComponentCallbacks(changes)
        lastCallAt = now()
        read()
    }

    private fun stop() {
        if (!running) return
        running = false
        touch.take()
        link.listeners.remove(this)
        app.unregisterReceiver(screen)
        app.unregisterComponentCallbacks(changes)
        main.removeCallbacks(poll)
        link.hold(HOLD, false)
        removeWindows()
        bubble = null
        last = null
        loaded?.release()
        loaded = null
        windowContext = null
    }

    /** 照現在的情況放出來、收起來。 */
    fun evaluate() {
        main.removeCallbacks(poll)
        val wanted = link.config.floating && link.paired && Settings.canDrawOverlays(app)
        if (!wanted && !(called && Settings.canDrawOverlays(app))) return stop()
        start()
        val awake = power.isInteractive
        // 螢幕關著又沒有「一直連著」時不連，和沒開浮窗一樣省電。
        link.hold(HOLD, awake)
        val now = System.currentTimeMillis()
        val show = awake && !capturing && FloatRules.shown(wanted, link.config.floatAt, now, XlLinkPlugin.inApp,
            keyguard.isKeyguardLocked, talk == null && full(), called)
        if (!show) {
            if (petView != null) removeWindows()
            speaks = false
            // 遊戲關掉、影片退出全螢幕沒有通知可收，隔一下看一次；螢幕關著、藏到明天時不看。
            if (awake && wanted && !XlLinkPlugin.inApp && now >= link.config.floatAt) main.postDelayed(poll, POLL_MS)
            return
        }
        if (loaded == null) return load()
        if (!attach()) return
        speaks = systemShown && !link.config.quiet
        tuck()
        retarget()
        showBubble()
        startLoop()
        main.postDelayed(poll, POLL_MS)
    }

    private fun undress() {
        if (petView != null) removeWindows()
        loaded = null
        stateKey = null
        evaluate()
    }

    private fun load() {
        if (loading) return
        loading = true
        val density = app.resources.displayMetrics.density
        worker.execute {
            val look = XlLooks(app).worn
            val scale: (PetPack) -> Float = { it.screenScale(HEIGHT_DP, density) }
            // 換過的外觀壞了就用原本那隻，不要什麼都沒有。
            val next = look.ifEmpty { null }?.let { sprites.load(it, worker, scale) } ?: sprites.load("whale-girl", worker, scale)
            next?.warmResident()
            main.post {
                loading = false
                loaded = next
                stateKey = null
                if (XlLooks(app).worn != look) undress() // 拿圖的時候又換了
                else if (next == null) Log.w(TAG, "pet pack missing") else evaluate()
            }
        }
    }

    /** 狀態列和導覽列都收起來了：在玩遊戲或看全螢幕影片。 */
    private fun full(): Boolean {
        if (Build.VERSION.SDK_INT < 30) return bars
        val insets = manager().currentWindowMetrics.windowInsets
        return !insets.isVisible(WindowInsets.Type.statusBars()) && !insets.isVisible(WindowInsets.Type.navigationBars())
    }

    /** Android 8 到 10 沒有地方問，由 [watchBars] 記著。 */
    private var bars = false
    private var probe: View? = null

    @Suppress("DEPRECATION")
    private fun watchBars() {
        if (Build.VERSION.SDK_INT >= 30 || probe != null) return
        val view = View(context())
        view.setOnSystemUiVisibilityChangeListener { flags ->
            val both = View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
            bars = flags and both == both
            main.post(poll)
        }
        if (add(view, baseParams(1, 1, WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE))) probe = view
    }

    // ---- TA說的 ----

    override fun messagesChanged() { main.post { if (running) read() } }

    override fun stateChanged() {
        main.post {
            if (!running) return@post
            if (link.typing) talk?.think(true) else if (wasTyping) talk?.think(false)
            wasTyping = link.typing
            if (petView != null) retarget() else evaluate()
        }
    }

    private fun read() {
        reading?.cancel()
        reading = scope.launch {
            val rows = withContext(Dispatchers.IO) { link.page(TALK_LINES, XlMessage.CHAT) }
            val hers = rows.lastOrNull { it.role == "her" }
            val seen = last
            last = hers?.key ?: ""
            if (seen == null) return@launch
            talk?.takeIf { !it.leaving }?.let { return@launch follow(it, rows, seen) }
            if (hers == null) return@launch
            if (hers.key != seen) return@launch heard(hers)
            // TA把剛說的那句改完整了，或那一則的按鈕按過了。
            bubble?.takeIf { it.key == hers.key }?.let { old ->
                val next = bubbleOf(hers)
                if (next.line != old.line || next.actions.size != old.actions.size) put(next)
            }
        }
    }

    private fun heard(message: XlMessage) {
        if (!speaks || link.config.quiet || message.gist().isEmpty()) return
        put(bubbleOf(message))
        lastCallAt = now()
        evaluate()
    }

    private fun bubbleOf(message: XlMessage): PetBubble {
        val at = System.currentTimeMillis() / 1000
        val rules = FloatRules.buttons(message, link.config.askUnlock, at)
        val buttons = rules.list.map { one ->
            BubbleAction(kindOf(one), one.label) { press(message.key, one) }
        }
        val chat = BubbleAction(BubbleAction.Kind.OPEN, app.getString(R.string.pet_see_chat)) { open(message.key) }
        val all = if (rules.more) buttons + chat else buttons
        return PetBubble(message.key, message.gist(), message.key, all, FloatRules.lasts(message.gist(), all.isNotEmpty()))
    }

    private fun put(next: PetBubble) {
        bubble = next
        main.removeCallbacks(bubbleOver)
        main.postDelayed(bubbleOver, next.lasts)
    }

    private fun drop() {
        bubble = null
        main.removeCallbacks(bubbleOver)
        removeBubble()
    }

    private fun press(key: String, button: FloatRules.Button) {
        bubbleView?.setBusy(true)
        talk?.setBusy(true)
        scope.launch {
            val say = withContext(Dispatchers.IO) {
                if (button.approve) when (link.approve(key)) {
                    null -> null
                    "expired" -> app.getString(R.string.pet_expired)
                    else -> app.getString(R.string.pet_failed)
                } else link.act(key, button.token, null, null, button.once)["say"] as String?
            }
            if (say == null) {
                if (bubble?.key == key) drop()
            } else {
                toast(say)
                bubbleView?.setBusy(false)
                talk?.run { setBusy(false); think(false) }
            }
            evaluate()
        }
    }

    // ---- 他對TA做的 ----

    private fun tellTouch(body: Json) {
        if ("touch" !in link.config.caps) return
        scope.launch {
            val reply = withContext(Dispatchers.IO) { link.touch(body) }
            val say = reply["say"] as? String
            val late = System.currentTimeMillis() / 1000 - (body["at"] as Long) > 10
            if (reply["ok"] != true || say.isNullOrEmpty() || late || petView == null || talk != null || bubble?.actions?.isNotEmpty() == true) return@launch
            put(PetBubble("touch:${body["id"]}", say, lasts = FloatRules.lasts(say, false)))
            lastCallAt = now()
            evaluate()
        }
    }

    // ---- TA的視窗 ----

    private fun context(): Context = windowContext ?: (if (Build.VERSION.SDK_INT >= 30) {
        val display = app.getSystemService(DisplayManager::class.java).getDisplay(Display.DEFAULT_DISPLAY)
        app.createDisplayContext(display).createWindowContext(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY, null)
    } else app).also { windowContext = it }

    private fun manager(): WindowManager = wm ?: context().getSystemService(WindowManager::class.java)

    @SuppressLint("DiscouragedPrivateApi")
    private fun baseParams(w: Int, h: Int, flags: Int) = WindowManager.LayoutParams(
        w, h, WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS or flags,
        PixelFormat.TRANSLUCENT,
    ).apply {
        gravity = Gravity.TOP or Gravity.LEFT
        title = app.getString(R.string.pet_window, XlNotification.Character.load(app).name)
        if (Build.VERSION.SDK_INT >= 28) layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
        if (Build.VERSION.SDK_INT >= 30) setFitInsetsTypes(0)
        // A window whose size and place change in one layout gets the system's ~0.4 s move
        // animation, and every move meanwhile is ignored. Our windows move themselves.
        if (Build.VERSION.SDK_INT >= 34) {
            setCanPlayMoveAnimation(false)
        } else {
            // The no-move-animation flag, what setCanPlayMoveAnimation sets.
            runCatching { javaClass.getField("privateFlags").run { setInt(this@apply, getInt(this@apply) or 0x40) } }
        }
    }

    private fun add(v: View, p: WindowManager.LayoutParams): Boolean = try {
        manager().addView(v, p)
        true
    } catch (error: Exception) {
        // 權限剛被收回，或系統不讓放：下一次 [evaluate] 再看。
        Log.w(TAG, "overlay add failed: ${error.javaClass.simpleName}")
        false
    }

    private fun update(v: View, p: WindowManager.LayoutParams) {
        if (v.parent == null && !v.isAttachedToWindow) return
        try { manager().updateViewLayout(v, p) } catch (error: Exception) { Log.w(TAG, "overlay update failed", error) }
    }

    private fun remove(v: View) {
        v.visibility = View.GONE
        v.animate().cancel()
        try { manager().removeViewImmediate(v) } catch (error: Exception) { Log.w(TAG, "overlay remove failed", error) }
    }

    private fun attach(): Boolean {
        petView?.let { if (it.isAttachedToWindow || it.parent != null) return true else removeWindows() }
        val ctx = context()
        wm = ctx.getSystemService(WindowManager::class.java)
        val view = PetView(ctx, gestures).apply { setSprites(loaded) }
        if (view.pixelWidth <= 0) return false
        view.contentDescription = XlNotification.Character.load(app).name
        systemShown = true
        watchBars()
        val at = EdgeSnap.position(dock, view.reach, safeArea(), edge())
        val params = baseParams(view.pixelWidth, view.pixelHeight, 0).apply { x = at.x; y = at.y }
        // The 「×」 goes in first, hidden, so the dragged pet stays above it.
        addTarget()
        if (!add(view, params)) {
            target?.let(::remove)
            target = null
            return false
        }
        petView = view
        petParams = params
        // 剛站出來，先讓他看得到，過一陣子沒理才縮。
        lastCallAt = now()
        stateKey = null
        enter(view)
        drawStill()
        return true
    }

    private fun removeWindows() {
        stopLoop()
        slideAnim?.cancel()
        slideAnim = null
        dismissMenu()
        removeTalk()
        removeBubble()
        target?.let(::remove)
        target = null
        petView?.let(::remove)
        petView = null
        petParams = null
        dragging = false
        petLift = 0
        tucking.reset()
        peeking.stop()
        leanAnim?.cancel()
        leanAnim = null
        player.endReaction()
        speaks = false
        probe?.let { if (!running) { remove(it); probe = null } }
    }

    private fun enter(v: PetView) {
        if (!motion()) return
        v.alpha = 0f
        v.scaleX = 0.9f
        v.scaleY = 0.9f
        v.pivotX = v.pixelWidth / 2f
        v.pivotY = v.pixelHeight.toFloat()
        v.animate().alpha(1f).scaleX(1f).scaleY(1f).setDuration(220).setInterpolator(OverlayMotion.emphasized).start()
    }

    private fun motion() = OverlayMotion.on()
    private fun edge() = context().dp(EDGE_DP)
    private fun now() = SystemClock.uptimeMillis()

    /** The screen minus status / navigation bars and the cutout. */
    private fun safeArea(): SafeArea {
        if (Build.VERSION.SDK_INT >= 30) {
            val m = manager().currentWindowMetrics
            val i = m.windowInsets.getInsetsIgnoringVisibility(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
            return SafeArea(m.bounds.width(), m.bounds.height(), i.left, i.top, i.right, i.bottom)
        }
        val dm = DisplayMetrics()
        @Suppress("DEPRECATION") val display = manager().defaultDisplay
        @Suppress("DEPRECATION") display.getRealMetrics(dm)
        @SuppressLint("DiscouragedApi", "InternalInsetResource")
        fun dimen(name: String) = app.resources.getIdentifier(name, "dimen", "android").takeIf { it != 0 }?.let(app.resources::getDimensionPixelSize) ?: 0
        val status = dimen("status_bar_height")
        val nav = dimen("navigation_bar_height")
        return when (display.rotation) {
            android.view.Surface.ROTATION_90 -> SafeArea(dm.widthPixels, dm.heightPixels, 0, status, nav, 0)
            android.view.Surface.ROTATION_270 -> SafeArea(dm.widthPixels, dm.heightPixels, nav, status, 0, 0)
            else -> SafeArea(dm.widthPixels, dm.heightPixels, 0, status, 0, nav)
        }
    }

    // ---- 站哪裡 ----

    private fun dockedRest(v: PetView, area: SafeArea = safeArea()): WindowPos =
        (if (tucking.tucked) EdgeSnap.tucked(dock, v.pixelWidth, v.reach, area, edge()) else EdgeSnap.position(dock, v.reach, area, edge()))
            .let { if (petLift == 0) it else WindowPos(it.x, it.y - petLift) }

    /** Moves with the keyboard; [glide]: on her own, back down once the talk is over. */
    private fun liftPet(to: Int, glide: Boolean = false) {
        if (petLift == to) return
        petLift = to
        val v = petView ?: return
        val p = petParams ?: return
        if (dragging || tucking.tucked) return
        if (glide) return slide(v, p, dockedRest(v)) { evaluate() }
        slideAnim?.cancel()
        placeRest(v, p, dockedRest(v))
        update(v, p)
    }

    /** Slides her in or out of the edge as [CompanionTuck] says. */
    private fun tuck() {
        val v = petView ?: return
        val p = petParams ?: return
        val want = tucking.wanted(bubble != null, blocked = dragging || talk != null || menuView != null, lastCallAt = lastCallAt, now = now())
        // A bubble while she is tucked or still sliding: at rest at once, so it is placed against her.
        if (bubble != null && !dragging && (tucking.tucked || slideAnim != null)) return untuckNow(v, p)
        if (want == tucking.tucked) {
            if (want && slideAnim == null) peeking.keepUp()
            return
        }
        tucking.tucked = want
        peeking.stop()
        edgePose()
        slide(v, p, dockedRest(v), if (want) peeking::schedule else null)
    }

    /** At rest out of the edge at once, for what is placed around her right after (a bubble, the menu, the talk). */
    private fun untuckNow(v: PetView, p: WindowManager.LayoutParams) {
        tucking.letGo()
        if (!tucking.tucked && slideAnim == null) return
        tucking.tucked = false
        peeking.stop()
        slideAnim?.cancel()
        slideAnim = null
        placeRest(v, p, dockedRest(v))
        update(v, p)
        edgePose()
    }

    /** Tucked, she leans on the edge ([looking]: round it, at the screen); out, upright. */
    private fun edgePose(looking: Boolean = false) {
        val v = petView ?: return
        val side = if (tucking.tucked) dock.side else null
        val to = when {
            side == null || looking -> 0f
            side == Side.LEFT -> -LEAN_DEG
            else -> LEAN_DEG
        }
        leanAnim?.cancel()
        leanAnim = null
        // Out of the edge she stands up at once: wholly on screen, a lean would reach past her window.
        if (!motion() || v.lean == to || side == null) {
            v.lean = to
            return
        }
        leanAnim = ValueAnimator.ofFloat(v.lean, to).apply {
            duration = 420
            interpolator = OverlayMotion.emphasized
            addUpdateListener { v.lean = it.animatedValue as Float }
            start()
        }
    }

    private fun canPeek() = tucking.tucked && motion() && petView != null && !dragging && slideAnim == null &&
        talk == null && menuView == null && systemShown && !asleep

    private fun peekMove() {
        val v = petView ?: return
        val p = petParams ?: return
        if (!tucking.tucked) return
        if (asleep) {
            peeking.stop()
            edgePose()
        }
        val home = dockedRest(v)
        val far = EdgeSnap.peek(home, dock.side, v.pixelWidth)
        placeRest(v, p, WindowPos(home.x + ((far.x - home.x) * peeking.out).roundToInt(), home.y))
        update(v, p)
    }

    private fun restPos(v: PetView, p: WindowManager.LayoutParams) = PetFrames.restOf(WindowPos(p.x, p.y), v.frame)

    private fun placeRest(v: PetView, p: WindowManager.LayoutParams, rest: WindowPos) {
        val at = PetFrames.windowAt(rest, v.frame)
        p.x = at.x
        p.y = at.y
    }

    /** Sizes the pet window to what it shows; the rest frame keeps its place, so the pet doesn't move on screen. */
    private fun fitFrame() {
        val v = petView ?: return
        val p = petParams ?: return
        val l = loaded ?: return
        val next = l.frames.frameFor(v.shown, dragging, v.fadingFrom)
        if (next == v.frame) return
        val rest = restPos(v, p)
        v.setFrame(next)
        p.width = next.width
        p.height = next.height
        placeRest(v, p, rest)
        if (dragging) EdgeSnap.clampDrag(p.x, p.y, p.width, p.height, safeArea()).let { p.x = it.x; p.y = it.y }
        update(v, p)
    }

    /** Slides the rest frame to [to]; the window follows with whatever frame it has at each step. */
    private fun slide(v: PetView, p: WindowManager.LayoutParams, to: WindowPos, then: (() -> Unit)?) {
        slideAnim?.cancel()
        if (!motion()) {
            placeRest(v, p, to)
            update(v, p)
            then?.invoke()
            return
        }
        val from = restPos(v, p)
        slideAnim = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 260
            interpolator = OverlayMotion.emphasized
            addUpdateListener { a ->
                if (petView !== v) return@addUpdateListener
                val f = a.animatedValue as Float
                placeRest(v, p, WindowPos((from.x + (to.x - from.x) * f).roundToInt(), (from.y + (to.y - from.y) * f).roundToInt()))
                update(v, p)
            }
            addListener(object : AnimatorListenerAdapter() {
                private var cancelled = false

                override fun onAnimationCancel(animation: Animator) { cancelled = true }

                override fun onAnimationEnd(animation: Animator) {
                    if (slideAnim === animation) slideAnim = null
                    if (!cancelled && petView === v) then?.invoke()
                }
            })
            start()
        }
    }

    // ---- 動作 ----

    private val asleep get() = (link.config.about["her"] as? Map<*, *>)?.get("state") == "asleep"

    /** 睡了、在想、剛說話，不然就是平常的樣子。 */
    private fun retarget() {
        val pack = loaded?.pack ?: return
        val state = when {
            asleep -> "sleeping"
            link.typing -> "thinking"
            bubble?.key != null -> "attention"
            else -> PetPack.IDLE
        }
        val key = if (state == "attention") "$state:${bubble?.id}" else state
        if (key == stateKey) return
        stateKey = key
        // Calm states hold a still frame and play one action every 8–15 s.
        val calm = when (state) {
            PetPack.IDLE, "attention" -> pack.primary(PetPack.IDLE, 0).let { base -> listOf(PetIdleItem(base, base.totalMs, 3)) } + pack.idlePool
            "sleeping" -> pack.primary(state, 0).let { listOf(PetIdleItem(it, it.totalMs, 1)) }
            else -> null
        }
        player.setState(pack.primary(if (state == "attention") PetPack.IDLE else state, 0), calm, null, now(), pack::playMsOf)
        // TA說話時高興一下，再回到平常。
        if (state == "attention" && !dragging) player.react(pack.primary(state, 0), loop = false, now())
        if (looping) restartLoop() else drawStill()
    }

    private fun react(kind: String, loop: Boolean, random: Boolean = true) {
        val pack = loaded?.pack ?: return
        val a = (if (random) pack.reaction(kind, Random.Default) else pack.reaction(kind)) ?: return
        player.react(a, loop, now())
        restartLoop()
    }

    private fun startLoop() {
        if (looping) {
            // System animations may have been re-enabled while no frame was scheduled.
            if (player.still && motion()) restartLoop()
            return
        }
        looping = true
        tick()
    }

    private fun restartLoop() {
        if (!looping) return
        frame?.let { Choreographer.getInstance().removeFrameCallback(it) }
        frame = null
        tick()
    }

    private fun stopLoop() {
        looping = false
        frame?.let { Choreographer.getInstance().removeFrameCallback(it) }
        frame = null
    }

    /** One frame, then sleep until the picture next changes (the still idle frame waits seconds). */
    private fun tick() {
        if (!looping) return
        val view = petView ?: return
        val l = loaded ?: return
        player.still = !motion()
        view.blends = !player.still
        val f = player.frame(now()) ?: return
        if (!view.show(f.anim, f.index)) {
            l.request(f.anim) { if (petView === view && loaded === l) redraw() }
            return
        }
        onShown()
        f.nextInMs?.let { delay ->
            lateinit var callback: Choreographer.FrameCallback
            callback = Choreographer.FrameCallback {
                if (frame === callback) {
                    frame = null
                    if (petView === view) tick()
                }
            }
            frame = callback
            Choreographer.getInstance().postFrameCallbackDelayed(callback, delay.coerceAtLeast(8))
        }
    }

    private fun drawStill() {
        val view = petView ?: return
        val l = loaded ?: return
        view.blends = false
        val f = player.frame(now()) ?: return
        if (view.show(f.anim, f.index)) onShown() else l.request(f.anim) { if (petView === view && loaded === l) redraw() }
    }

    private fun onShown() {
        fitFrame()
        followBubble()
    }

    private fun redraw() {
        if (looping) restartLoop() else drawStill()
    }

    // ---- 摸、拖 ----

    private fun touched() {
        lastCallAt = now()
    }

    private val gestures = object : PetView.Listener {
        override fun onBlendEnd() { if (petView != null) fitFrame() }

        override fun onDragStart() {
            val v = petView ?: return
            val p = petParams ?: return
            val area = safeArea()
            // Picked up from the edge: at the untucked dock first, else the drag clamps her on
            // screen and she stays put until the finger has covered the hidden part.
            val offEdge = tucking.tucked || p.x < 0 || p.x + p.width > area.screenW
            slideAnim?.cancel()
            peeking.stop()
            tucking.letGo()
            if (offEdge) {
                tucking.tucked = false
                placeRest(v, p, dockedRest(v, area))
                update(v, p)
                edgePose()
            }
            // Kept as the rest frame's place: the window grows around the lifted pose (fitFrame).
            dragStart = restPos(v, p)
            dropAt = dragStart
            dragging = true
            touched()
            dismissMenu()
            removeBubble()
            showTarget()
            react("drag", loop = true, random = false)
            startLoop()
        }

        override fun onDrag(dx: Int, dy: Int) {
            val v = petView ?: return
            val p = petParams ?: return
            val s = dragStart ?: return
            val area = safeArea()
            val pos = EdgeSnap.carry(s, dx, dy, v.frame, area)
            p.x = pos.x
            p.y = pos.y
            update(v, p)
            // Release and 「×」 read the rest frame where the finger puts it, kept on screen.
            dropAt = EdgeSnap.clampDrag(s.x + dx, s.y + dy, v.pixelWidth, v.pixelHeight, area)
            val center = targetCenter
            target?.setArmed(center != null && EdgeSnap.overDismiss(dropAt!!, v.pixelWidth, v.pixelHeight, center, v.context.dp(TARGET_DP)))
        }

        override fun onDragEnd(velocityX: Float) {
            val v = petView ?: return
            val p = petParams ?: return
            dragging = false
            player.endReaction()
            val dismiss = target?.armed == true
            hideTarget()
            touched()
            if (dismiss) return putAway()
            touch.add("drag")
            redraw()
            fitFrame()
            val area = safeArea()
            dock = EdgeSnap.dockFor(dropAt ?: restPos(v, p), v.pixelWidth, v.reach, area, edge(), velocityX)
            // Flung at a side, she tucks into it; a tap brings her back.
            val flung = abs(velocityX) >= EdgeSnap.FLING_PX_PER_S
            if (flung) {
                tucking.putAway()
                drop()
                tucking.tucked = true
                edgePose()
            }
            prefs.edit { putString("side", if (dock.side == Side.LEFT) "left" else "right"); putFloat("y", dock.yFraction) }
            slide(v, p, dockedRest(v, area)) {
                if (flung && tucking.tucked) peeking.schedule()
                evaluate()
            }
        }

        override fun onDragCancel() {
            dragging = false
            player.endReaction()
            hideTarget()
            redraw()
            val v = petView ?: return
            slide(v, petParams ?: return, dockedRest(v)) { evaluate() }
        }

        override fun onPoke(leftHalf: Boolean) {
            touched()
            dismissMenu()
            // Tucked away, a tap only brings her back out (evaluate slides her).
            if (tucking.tucked) {
                tucking.letGo()
                return evaluate()
            }
            // The same touch has just closed the talk: a tap on her ends it, too.
            if (now() - talkClosedAt < CLOSED_MS) return
            if (!asleep) react(if (leftHalf) "tapLeft" else "tapRight", loop = false)
            touch.add("tap")
        }

        override fun onTap(leftHalf: Boolean) {
            touched()
            dismissMenu()
            if (now() - talkClosedAt < CLOSED_MS) return
            openTalk()
        }

        override fun onLongPress(rawX: Float?, rawY: Float?) {
            touched()
            // The fan blooms around where she is: out from the edge first.
            petView?.let { v -> petParams?.let { untuckNow(v, it) } }
            showMenu(rawX, rawY)
        }

        override fun onMenuMove(rawX: Float, rawY: Float) { menuView?.movePointer(rawX, rawY) }

        override fun onMenuEnd(rawX: Float, rawY: Float, cancelled: Boolean) {
            menuView?.endPointer(rawX, rawY, cancelled) ?: return
            waitMenu()
        }

        override fun onShownChanged(shown: Boolean) {
            // Hidden by the system (another app's setHideOverlayWindows): wait, don't re-add.
            if (shown == systemShown) return
            systemShown = shown
            if (!shown) dismissMenu()
            main.post(poll)
        }
    }

    // ---- 拖上去就收起來的那顆 ----

    private fun addTarget() {
        val ctx = context()
        val size = (ctx.dp(TARGET_DP) * 1.2f).roundToInt()
        val c = EdgeSnap.dismissCenter(safeArea(), size, ctx.dp(TARGET_GAP_DP))
        val view = DismissTargetView(ctx).apply { visibility = View.GONE }
        val params = baseParams(size, size, WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE).apply { x = c.x - size / 2; y = c.y - size / 2 }
        if (add(view, params)) {
            target = view
            targetCenter = c
        }
    }

    private fun showTarget() {
        val view = target ?: return
        view.setArmed(false)
        view.visibility = View.VISIBLE
        if (motion()) {
            view.alpha = 0f
            view.animate().alpha(1f).setDuration(150).start()
        }
    }

    private fun hideTarget() {
        target?.let {
            it.animate().cancel()
            it.visibility = View.GONE
        }
    }

    /** 拖到 ×：不浮著了，要他自己再開。 */
    private fun putAway() {
        if (link.config.floating) {
            toast(app.getString(R.string.pet_put_away))
            link.note("float_off")
        }
        called = false
        turn(app, link, on = false)
    }

    // ---- 泡泡 ----

    private fun showBubble() {
        val b = bubble
        if (b == null || dragging || slideAnim != null || menuView != null || closingMenu != null || talk != null) return removeBubble()
        if (bubbleView != null && bubbleShown === b) return
        val again = bubbleShown?.id == b.id
        removeBubble()
        val ctx = context()
        val view = BubbleView(ctx) { if (bubble === b) openTalk() }
        view.bind(b.line)
        if (b.actions.isNotEmpty()) {
            view.setActions(b.actions, armedAt = 0) {}
            // 「照這樣做」要看得到整段才給按：字被截掉就先到聊天看完。
            view.measureCard()
            val whole = view.textWhole()
            val actions = if (whole) b.actions else b.actions.filter { it.kind != BubbleAction.Kind.MAIN }
                .ifEmpty { listOf(BubbleAction(BubbleAction.Kind.OPEN, app.getString(R.string.pet_see_chat)) { open(b.key) }) }
            view.setActions(actions, if (again) 0 else now() + ARM_MS) { it.run() }
        }
        val card = view.measureCard()
        val place = bubblePlace(card, view.tailPx) ?: return
        view.setTail(place.tailAt, place.tail)
        val s = view.shadePx
        val params = baseParams(place.w + 2 * s, place.h + 2 * s, 0).apply { x = place.pos.x - s; y = place.pos.y - s }
        if (!add(view, params)) return
        bubbleView = view
        bubbleShown = b
        bubbleParams = params
        bubbleCard = card
        bubbleFor = petView?.shown?.name
        if (again || !motion()) return
        // Comes out of the tail's side, towards where it rests, growing a little from the tail's tip.
        val d = ctx.dp(4f).toFloat()
        view.alpha = 0f
        view.scaleX = 0.94f
        view.scaleY = 0.94f
        when (place.tail) {
            Tail.DOWN -> { view.translationY = d; view.pivotX = (s + place.tailAt).toFloat(); view.pivotY = (s + place.h).toFloat() }
            Tail.UP -> { view.translationY = -d; view.pivotX = (s + place.tailAt).toFloat(); view.pivotY = s.toFloat() }
            Tail.RIGHT -> { view.translationX = d; view.pivotX = (s + place.w).toFloat(); view.pivotY = (s + place.tailAt).toFloat() }
            Tail.LEFT -> { view.translationX = -d; view.pivotX = s.toFloat(); view.pivotY = (s + place.tailAt).toFloat() }
        }
        view.animate().alpha(1f).scaleX(1f).scaleY(1f).translationX(0f).translationY(0f)
            .setDuration(220).setInterpolator(OverlayMotion.emphasized).start()
    }

    /** Over the body and the current animation's cell, so a jump or a thought cloud stays in front of it. */
    private fun bubblePlace(card: Pair<Int, Int>, tailPx: Int): BubblePlacement? {
        val pv = petView ?: return null
        val f = loaded?.frames ?: return null
        val rest = restPos(pv, petParams ?: return null)
        val ctx = context()
        return EdgeSnap.bubble(f.body.at(rest), f.art(pv.shown).at(rest), dock.side, card.first, card.second, tailPx, safeArea(),
            gap = ctx.dp(4f), margin = edge(), tailInset = ctx.dp(20f))
    }

    /** The picture under a bubble changed (idle to a jump, say): the bubble glides to its place over the new one. */
    private fun followBubble() {
        val view = bubbleView ?: return
        val p = bubbleParams ?: return
        val shown = petView?.shown?.name
        if (shown == bubbleFor) return
        bubbleFor = shown
        val place = bubblePlace(bubbleCard ?: return, view.tailPx) ?: return
        bubbleMove?.cancel()
        view.setTail(place.tailAt, place.tail)
        val s = view.shadePx
        p.width = place.w + 2 * s
        p.height = place.h + 2 * s
        val from = WindowPos(p.x, p.y)
        val to = WindowPos(place.pos.x - s, place.pos.y - s)
        if (!motion() || from == to) {
            p.x = to.x
            p.y = to.y
            return update(view, p)
        }
        bubbleMove = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 200
            interpolator = OverlayMotion.emphasized
            addUpdateListener { a ->
                if (bubbleParams !== p) return@addUpdateListener
                val t = a.animatedValue as Float
                p.x = (from.x + (to.x - from.x) * t).roundToInt()
                p.y = (from.y + (to.y - from.y) * t).roundToInt()
                update(view, p)
            }
            start()
        }
    }

    private fun removeBubble() {
        bubbleMove?.cancel()
        bubbleMove = null
        bubbleView?.let(::remove)
        bubbleView = null
        bubbleShown = null
        bubbleParams = null
        bubbleCard = null
        bubbleFor = null
    }

    // ---- 轉盤 ----

    private fun showMenu(rawX: Float?, rawY: Float?) {
        dismissMenu()
        slideAnim?.cancel()
        removeBubble()
        val rows = PetMenuItem.entries.map { item ->
            val label = app.getString(LABELS.getValue(item))
            PetMenuView.Row(label, item = item, shortLabel = label) { pick(item) }
        }
        val view = PetMenuView(context(), rows, onOutside = { dismissMenu(animated = true) }, motion = ::motion)
        val params = baseParams(0, 0, WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH)
        if (!placeMenu(view, params) || !add(view, params)) return
        menuView = view
        if (rawX != null && rawY != null) view.beginPointer(rawX, rawY)
        waitMenu()
    }

    private fun waitMenu() {
        main.removeCallbacks(menuOver)
        main.postDelayed(menuOver, MENU_MS)
    }

    private fun placeMenu(view: PetMenuView, params: WindowManager.LayoutParams): Boolean {
        val rest = restPos(petView ?: return false, petParams ?: return false)
        val body = loaded?.frames?.body?.at(rest) ?: return false
        val res = context().resources
        val g = PetWheelGeometry.fit(view.rowCount, dock.side, body.centerX.toFloat(), body.centerY.toFloat(), safeArea(),
            res.displayMetrics.density, res.configuration.fontScale, view.labelWidth())
        view.place(g)
        params.width = g.bounds.width
        params.height = g.bounds.height
        params.x = g.bounds.left
        params.y = g.bounds.top
        return true
    }

    private fun dismissMenu(animated: Boolean = false) {
        main.removeCallbacks(menuOver)
        closingMenu?.let(::remove)
        closingMenu = null
        val view = menuView ?: return
        menuView = null
        if (!animated || !motion()) return remove(view)
        closingMenu = view
        view.close {
            if (closingMenu !== view) return@close
            remove(view)
            closingMenu = null
            evaluate()
        }
    }

    private fun pick(item: PetMenuItem) {
        dismissMenu(animated = true)
        touched()
        if (FloatRules.putAway(item)) link.note("float_off", app.getString(if (item == PetMenuItem.TUCK) R.string.pet_tuck else R.string.pet_today))
        when (item) {
            PetMenuItem.ASK -> openTalk()
            PetMenuItem.SCREENSHOT -> capture()
            PetMenuItem.ROOM -> open(HOME)
            PetMenuItem.TUCK -> {
                tucking.putAway()
                drop()
                evaluate()
            }
            PetMenuItem.SNOOZE -> {
                link.config.floatAt = FloatRules.tomorrow(System.currentTimeMillis())
                toast(app.getString(R.string.pet_hidden_today))
                called = false
                evaluate()
            }
        }
    }

    // ---- 對話框 ----

    /** 旁邊開對話框。 */
    private fun openTalk() {
        talk?.let { open ->
            // 已經在說話了：圖和這一頁的文字接上去。
            open.setShot(shot?.let(::small))
            open.setStatus(if (pageText == null) null else app.getString(R.string.pet_with_page))
            return
        }
        val v = petView ?: return
        val p = petParams ?: return
        dismissMenu()
        untuckNow(v, p)
        val ctx = context()
        val rest = EdgeSnap.position(dock, v.reach, safeArea(), edge())
        val body = loaded?.frames?.body?.at(rest) ?: return
        // The pixel pet's talk keeps clear of every frame she may play.
        val pet = ScreenRect(rest.x + v.reach.left, body.top, rest.x + v.reach.right, body.bottom)
        val said = bubble?.takeIf { it === bubbleShown }
        val from = said?.let { bubbleRect() }
        val view = TalkView(ctx, talkListener, dock.side, motion())
        said?.let { view.herLine(it.id, it.line) }
        view.input.setText(draft)
        view.setShot(shot?.let(::small))
        view.setStatus(if (pageText == null) null else app.getString(R.string.pet_with_page))
        val params = baseParams(0, WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH).apply {
            // The one window that takes focus, and only while it is open: the keyboard needs it.
            flags = flags and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE.inv()
            softInputMode = WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE or
                if (Build.VERSION.SDK_INT >= 30) WindowManager.LayoutParams.SOFT_INPUT_ADJUST_NOTHING else WindowManager.LayoutParams.SOFT_INPUT_ADJUST_PAN
            gravity = Gravity.BOTTOM or Gravity.LEFT
        }
        talkKeyboard = null
        talkPet = pet
        seatTalk(view, params, pet)
        if (!add(view, params)) return
        talk = view
        talkParams = params
        main.removeCallbacks(bubbleOver)
        view.open(from)
        view.onShown { if (talk === view) drop() }
        view.input.setSelection(view.input.length())
        view.input.requestFocus()
        view.input.post { if (talk === view) ctx.getSystemService(InputMethodManager::class.java)?.showSoftInput(view.input, 0) }
        link.note("side")
        scope.launch {
            val rows = withContext(Dispatchers.IO) { link.page(TALK_LINES, XlMessage.CHAT).also { link.glanced() } }
            if (talk !== view) return@launch
            last = rows.lastOrNull { it.role == "her" }?.key ?: ""
            view.setRecent(rows.filter { it.gist().isNotEmpty() }.map { TalkLine(it.role == "me", it.gist()) })
            offer(view, rows)
            if (link.typing) view.think(true)
        }
        evaluate()
    }

    /** 對話框開著時TA又說了：接在下面。 */
    private suspend fun follow(view: TalkView, rows: List<XlMessage>, seen: String) {
        val hers = rows.filter { it.role == "her" && it.gist().isNotEmpty() }
        val from = hers.indexOfLast { it.key == seen } + 1
        for ((i, row) in hers.withIndex()) if (i >= from || view.hasLine(row.key)) view.herLine(row.key, row.gist())
        if (rows.lastOrNull { it.role == "me" }?.send == XlMessage.FAILED) view.setStatus(app.getString(R.string.pet_not_sent))
        offer(view, rows)
        withContext(Dispatchers.IO) { link.glanced() }
    }

    /** TA最後那句附的選項也放進對話框；他後來又說了別的就收掉。 */
    private fun offer(view: TalkView, rows: List<XlMessage>) {
        val latest = rows.lastOrNull()?.takeIf { it.role == "her" } ?: return view.setAnswers(emptyList())
        val rules = FloatRules.buttons(latest, link.config.askUnlock, System.currentTimeMillis() / 1000)
        val list = rules.list.map { one ->
            BubbleAction(kindOf(one), one.label) {
                if (one.once) view.say(one.label, answering = true)
                press(latest.key, one)
            }
        }
        view.setAnswers(if (rules.more) list + BubbleAction(BubbleAction.Kind.OPEN, app.getString(R.string.pet_see_chat)) { closeTalk(); open(latest.key) } else list)
    }

    private fun kindOf(one: FloatRules.Button) =
        if (one.danger) BubbleAction.Kind.DANGER else if (one.approve) BubbleAction.Kind.MAIN else BubbleAction.Kind.PLAIN

    /** The bubble's card on the screen, its tail left out. */
    private fun bubbleRect(): ScreenRect? {
        val s = (bubbleView ?: return null).shadePx
        val p = bubbleParams ?: return null
        val (w, h) = bubbleCard ?: return null
        return ScreenRect(p.x + s, p.y + s, p.x + s + w, p.y + s + h)
    }

    private fun seatTalk(view: TalkView, p: WindowManager.LayoutParams, pet: ScreenRect): TalkPlace {
        val ctx = view.context
        val area = safeArea()
        val s = view.shadePx
        val place = TalkPlace.of(pet, dock.side, area, talkKeyboard, ctx.dp(8f), edge(), ctx.dp(TALK_MIN_DP), ctx.dp(TALK_MAX_DP), ctx.dp(TALK_LEAST_DP),
            ctx.dp(TalkView.OVER_DP))
        view.headroom = place.room
        p.x = place.left - s
        p.width = place.width + 2 * s
        p.y = area.screenH - place.bottom - s
        return place
    }

    private val talkListener = object : TalkListener {
        override fun onSend(text: String) {
            val view = talk ?: return
            if (view.leaving) return
            touched()
            val picture = shot
            val page = pageText
            view.say(text.ifEmpty { app.getString(R.string.pet_picture) }, answering = true)
            view.setShot(null)
            view.setStatus(null)
            shot = null
            pageText = null
            draft = ""
            scope.launch {
                val bad = withContext(Dispatchers.IO) { deliver(text, picture, page) }
                if (bad != null) if (talk === view) view.setStatus(bad) else toast(bad)
            }
        }

        override fun onDraft(text: String) { draft = text }

        override fun onDropShot() {
            shot?.delete()
            shot = null
            talk?.setShot(null)
        }

        override fun onClose() = closeTalk()

        override fun onKeyboard(top: Int?) {
            talkKeyboard = top
            val view = talk ?: return
            val p = talkParams ?: return
            val place = seatTalk(view, p, talkPet ?: return)
            update(view, p)
            liftPet(place.lift)
        }

        override fun onOpenRoom() {
            closeTalk()
            open(CHAT)
        }
    }

    /** 和聊天頁走同一條路。圖和這一頁的文字先收進手機，跟著這一則一起傳。送不了回要給他看的一句。 */
    private suspend fun deliver(text: String, picture: File?, page: String?): String? {
        val files = mutableListOf<Json>()
        for ((file, name, mime) in listOfNotNull(
            picture?.let { Triple(it, app.getString(R.string.pet_shot_name), "image/jpeg") },
            page?.let { Triple(File(app.cacheDir, "page.txt").apply { writeText(it) }, app.getString(R.string.pet_page_name), "text/plain") },
        )) {
            val kept = link.files.take(file, name, mime)
            file.delete()
            @Suppress("UNCHECKED_CAST")
            files += kept["file"] as Json? ?: return kept["say"] as String?
        }
        link.send(text, files = files)
        return null
    }

    /** The person is done: the app below has the focus back at once, the talk folds away meanwhile. */
    private fun closeTalk() {
        val view = talk ?: return
        val p = talkParams ?: return
        talkClosedAt = now()
        if (view.leaving) return
        p.flags = p.flags or WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
        update(view, p)
        shot?.delete()
        shot = null
        pageText = null
        called = false
        touched()
        view.leave {
            if (talk !== view) return@leave
            removeTalk()
            evaluate()
        }
    }

    private fun removeTalk() {
        val view = talk ?: return
        talk = null
        talkParams = null
        talkPet = null
        talkKeyboard = null
        remove(view)
        liftPet(0, glide = petView != null)
    }

    private fun small(file: File): Bitmap? =
        BitmapFactory.decodeFile(file.path, BitmapFactory.Options().apply { inSampleSize = 4 })

    // ---- 叫出來、截圖 ----

    /** 叫TA出來說話；[page] 是要一起帶上的這一頁文字，[picture] 是截下來的畫面。沒有懸浮權限時回 false。 */
    fun call(page: String? = null, picture: File? = null): Boolean {
        if (!Settings.canDrawOverlays(app)) return false
        called = true
        pageText = page ?: pageText
        shot = picture ?: shot
        capturing = false
        evaluate()
        // 圖還沒讀好：等一下。
        var tries = 0
        fun ready() {
            if (petView != null) openTalk() else if (called && tries++ < 40) main.postDelayed(::ready, 100)
        }
        ready()
        return true
    }

    private fun capture() {
        capturing = true
        evaluate()
        main.postDelayed({
            if (!XlAssistantService.shoot() && !XlShot.start(app)) captured(null)
        }, 180)
    }

    /** 截好了（或他不要截）。 */
    fun captured(picture: File?) {
        capturing = false
        if (picture == null) evaluate() else call(picture = picture)
    }

    private fun open(key: String?) {
        if (bubble != null) drop()
        app.startActivity(Intent(app, MainActivity::class.java).putExtra(XlNotification.OPEN_KEY, key ?: CHAT)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP))
    }

    private fun toast(say: String) = Toast.makeText(app, say, Toast.LENGTH_LONG).show()

    companion object {
        private const val TAG = "XlFloat"
        private const val HOLD = "float"

        /** 打開 App 到TA的房間、到聊天（lib/chat/chat_page.dart 的 `_open`）。 */
        const val HOME = "home"
        const val CHAT = "chat"
        private const val HEIGHT_DP = 52f
        private const val EDGE_DP = 8f
        private const val TUCK_AFTER_MS = 30_000L
        private const val LEAN_DEG = 8f
        private const val POLL_MS = 2_000L
        private const val MENU_MS = 8_000L
        private const val TARGET_DP = 56f
        private const val TARGET_GAP_DP = 28f
        private const val ARM_MS = 600L
        private const val CLOSED_MS = 500L
        private const val TALK_MIN_DP = 240f
        private const val TALK_MAX_DP = 360f
        private const val TALK_LEAST_DP = 260f
        private const val TALK_LINES = 30
        private val LABELS = mapOf(PetMenuItem.ASK to R.string.pet_ask, PetMenuItem.SCREENSHOT to R.string.pet_screenshot,
            PetMenuItem.ROOM to R.string.pet_room, PetMenuItem.TUCK to R.string.pet_tuck, PetMenuItem.SNOOZE to R.string.pet_snooze)

        /** TA在畫面上、看得到：這時候來的訊息泡泡會說，通知不出聲。 */
        @Volatile var speaks = false
            private set

        @Volatile private var instance: XlFloat? = null

        fun get(context: Context): XlFloat = instance ?: synchronized(this) {
            instance ?: context.applicationContext.let { XlFloat(it, XlLink.get(it)) }.also { instance = it }
        }

        /** 開關變了、App 進出前景。沒開過就什麼都不做。 */
        fun refresh(context: Context) {
            if (instance != null || XlLink.get(context).config.floating) Handler(Looper.getMainLooper()).post { get(context).evaluate() }
        }

        /** 他換了TA的外觀：浮著的那隻重新拿圖。 */
        fun dressed(context: Context) {
            if (instance != null) Handler(Looper.getMainLooper()).post { get(context).undress() }
        }

        /** 開或關「浮在別的 App 上」。 */
        fun turn(context: Context, link: XlLink, on: Boolean) {
            link.config.floating = on
            if (on) {
                link.config.floatAt = 0
                XlAlwaysOnService.start(context)
            } else if (!link.config.alwaysOn) XlAlwaysOnService.stop(context)
            link.listeners.forEach { it.stateChanged() }
            refresh(context)
        }
    }
}
