// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT
// 通道和要權限的流程搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-Go
// app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/companion/CompanionAlwaysOnPlugin.kt，commit b3922cc8。
// 改動：通道改成訊息和連線；通知權限用系統的對話框要（它的 targetSdk 28 不行，我們可以）；電量監看拿掉。
package app.buddy.phone

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import com.nimbusds.jose.util.JSONArrayUtils
import com.nimbusds.jose.util.JSONObjectUtils
import io.flutter.embedding.engine.plugins.FlutterPlugin
import io.flutter.embedding.engine.plugins.activity.ActivityAware
import io.flutter.embedding.engine.plugins.activity.ActivityPluginBinding
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import io.flutter.plugin.common.PluginRegistry
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import app.buddy.phone.pet.XlFloat
import java.io.File
import java.io.IOException

/** 畫面和 [XlLink] 之間的通道。參數和回傳見 lib/link/link.dart。 */
class XlLinkPlugin : FlutterPlugin, ActivityAware, PluginRegistry.RequestPermissionsResultListener,
    PluginRegistry.NewIntentListener, EventChannel.StreamHandler, XlLink.Listener {
    private lateinit var context: Context
    private lateinit var link: XlLink
    private lateinit var updater: XlUpdater
    private val looks by lazy { XlLooks(context) }
    private lateinit var method: MethodChannel
    private lateinit var events: EventChannel
    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var activity: ActivityPluginBinding? = null
    private var sink: EventChannel.EventSink? = null
    private var afterPermission: (() -> Unit)? = null

    /** App 還沒起來就點了通知或連結：等畫面開始聽再給。 */
    private val waiting = ArrayDeque<Map<String, Any?>>()

    override fun onAttachedToEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        context = binding.applicationContext
        link = XlLink.get(context)
        updater = XlUpdater.get(context)
        link.listeners.add(this)
        method = MethodChannel(binding.binaryMessenger, "app.buddy.phone/link")
        method.setMethodCallHandler(::onCall)
        events = EventChannel(binding.binaryMessenger, "app.buddy.phone/link/events")
        events.setStreamHandler(this)
    }

    override fun onDetachedFromEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        link.listeners.remove(this)
        method.setMethodCallHandler(null)
        events.setStreamHandler(null)
        scope.cancel()
    }

    private fun onCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "setAlwaysOn" -> return setAlwaysOn(call.argument<Boolean>("on") == true, result)
            "assistantSettings" -> return result.success(XlAssistant.openSettings(context))
            "setSharePage" -> { XlAssistant.setSharePage(context, call.argument<Boolean>("on") == true); stateChanged(); return result.success(null) }
            "setFloat" -> return result.success(setFloat(call.argument<Boolean>("on") == true))
            "requestNotifications" -> return requestNotifications { result.success(null) }
            "allowPhone" -> return allowPhone(call.argument<String>("what")!!, result)
            "openNotificationSettings" -> return result.success(openNotificationSettings())
            "requestBattery" -> return result.success(requestBattery())
            "update" -> return result.success(updater.start(confirm = { open(it) == true }, launcher = { activity?.activity }))
            "updateCancel" -> return result.success(updater.cancel())
            "share" -> return result.success(share(call.argument<String>("text").orEmpty()))
        }
        scope.launch {
            try {
                result.success(withContext(Dispatchers.IO) { answer(call) })
            } catch (_: NotImplementedError) {
                result.notImplemented()
            } catch (error: Exception) {
                result.error("link", error.javaClass.simpleName, null)
            }
        }
    }

    private suspend fun answer(call: MethodCall): Any? {
        fun key() = call.argument<String>("key")!!
        when (call.method) {
            "state" -> return state()
            "messages" -> return link.page(call.argument<Int>("limit")!!, call.argument<String>("room")!!).map(::row)
            "send" -> link.send(call.argument<String>("text")!!, call.argument<String>("quote"),
                call.argument<String>("files")?.let { files -> JSONArrayUtils.parse(files).mapNotNull { @Suppress("UNCHECKED_CAST") (it as? Json) } }.orEmpty())
            "attach" -> return JSONObjectUtils.toJSONString(attach(call.argument<String>("path")!!,
                call.argument<String>("name")!!, call.argument<String>("mime")))
            "cancel" -> link.cancel(key())
            "retry" -> link.retry(key())
            "expire" -> link.expire(key(), call.argument<Number>("at")?.toLong())
            "act" -> return link.act(key(), call.argument<String>("token")!!, call.argument<String>("id"),
                call.argument<String>("value"), call.argument<Boolean>("once") == true, call.argument<Boolean>("unlocked") == true)
            "react" -> return link.react(key(), call.argument<String>("emoji")!!, call.argument<Boolean>("on") == true)
            "view" -> return JSONObjectUtils.toJSONString(link.view(call.argument<String>("name")!!))
            "call" -> return JSONObjectUtils.toJSONString(link.call(call.argument<String>("path")!!,
                JSONObjectUtils.parse(call.argument<String>("body")!!)))
            "file" -> return JSONObjectUtils.toJSONString(link.files.get(call.argument<String>("id")!!,
                call.argument<String>("sha256")!!, call.argument<Number>("size")?.toLong() ?: 0))
            "discard" -> link.discard(key())
            "did" -> link.did(call.argument<String>("what")!!, call.argument<String>("name").orEmpty(), call.argument<Int>("n") ?: 1,
                call.argument<Number>("at")!!.toLong())
            "approve" -> return link.approve(key())
            "pair" -> return link.pair(call.argument<String>("link")!!).also { if (it == null) resume() }
            "notPairLink" -> link.notPairLink()
            "unpair" -> {
                // 先解除再停服務：服務停的時候看到已經沒配對，就不會自己重開。
                link.unpair(call.argument<Boolean>("clear") == true)
                XlAlwaysOnService.stop(context)
                XlWorker.watch(context, false)
                XlFloat.refresh(context)
            }
            // 已經退場的舊畫面說的不算，新的還在看。
            "setVisible" -> if (speaks(activity?.activity)) link.setVisible(call.argument<Boolean>("visible") == true)
            "seen" -> link.see(call.argument<String>("room")!!, key())
            "quiet" -> link.quiet(call.argument<Number>("until")!!.toLong())
            "setAskUnlock" -> {
                link.config.askUnlock = call.argument<Boolean>("on") == true
                stateChanged()
            }
            "setCharacter" -> XlConfig.setCharacter(context, call.argument<String>("id")!!)
            "retryNow" -> link.retryNow()
            "looks" -> return looks.all()
            "putLook" -> return looks.put(File(call.argument<String>("path")!!), call.argument<String>("id")!!, call.argument<String>("name")!!,
                call.argument<String>("author").orEmpty(), call.argument<String>("sha")!!)
            "wearLook" -> { looks.wear(call.argument<String>("id")!!); dressed() }
            "dropLook" -> { looks.drop(call.argument<String>("id")!!); dressed() }
            "pausePhone" -> { link.config.phonePaused = call.argument<Boolean>("on") == true; stateChanged() }
            "phoneApps" -> return link.phone.apps()
            "skipApp" -> {
                val pkg = call.argument<String>("pkg")!!
                link.config.phoneSkip = if (call.argument<Boolean>("skip") == true) link.config.phoneSkip + pkg else link.config.phoneSkip - pkg
                stateChanged()
            }
            else -> throw NotImplementedError(call.method)
        }
        return null
    }

    /** [source] 是暫存檔的路徑，或別的 App 給的 `content:`。收進來就刪掉暫存的那一份，原檔的位置資訊不留在手機裡。 */
    private fun attach(source: String, name: String, mime: String?): Json {
        val clean = XlFilesPlugin.safeName(name)
        val type = XlFilesPlugin.mimeOf(mime, clean)
        val file = if (!source.startsWith("content:")) File(source) else try {
            val uri = Uri.parse(source)
            if (!XlIncoming.readable(uri, context.packageName)) throw IOException("own")
            XlIncoming(context, uri).copy(type)
        } catch (_: XlIncoming.TooBig) {
            return mapOf("ok" to false, "why" to "too_big", "say" to XlUpload.TOO_BIG)
        } catch (_: IOException) {
            return mapOf("ok" to false, "why" to "missing", "say" to "這個檔案讀不到")
        }
        return link.files.take(file, clean, type).also {
            if (file.canonicalPath.startsWith(context.cacheDir.canonicalPath + File.separator)) file.delete()
        }
    }

    private fun row(m: XlMessage): Map<String, Any?> = mapOf("key" to m.key, "seq" to m.seq, "role" to m.role,
        "kind" to m.kind, "text" to m.text, "at" to m.at, "send" to m.send, "why" to m.why,
        "token" to m.token, "label" to m.label, "approval" to m.approval,
        "room" to m.room, "extra" to m.extra, "have" to link.files.keptIn(m.extra))

    private val version by lazy { context.packageManager.getPackageInfo(context.packageName, 0).versionName.orEmpty() }

    private fun state(): Map<String, Any?> = mapOf("status" to link.status.name.lowercase(),
        "name" to link.config.name, "label" to context.getString(R.string.app_name), "address" to link.config.address, "typing" to link.typing,
        "askUnlock" to link.config.askUnlock, "quietUntil" to link.config.quietUntil, "alwaysOn" to link.config.alwaysOn, "notifications" to XlNotification.allowed(context),
        "floating" to (link.config.floating && Settings.canDrawOverlays(context)), "canAssist" to XlAssistant.available, "assistant" to XlAssistant.selected(context),
        "sharePage" to XlAssistant.sharePage(context), "canFloat" to Settings.canDrawOverlays(context), "floatAt" to link.config.floatAt,
        "batteryExempt" to batteryExempt(), "lastContact" to link.config.lastContact,
        "about" to JSONObjectUtils.toJSONString(link.config.about), "seen" to link.config.seen,
        "version" to version, "code" to updater.code, "phone" to link.phone.state, "look" to looks.state,
        "update" to mapOf("phase" to updater.phase.name.lowercase(), "got" to updater.got, "say" to updater.say))

    // ---- 一直連著、權限 ----

    private fun setAlwaysOn(on: Boolean, result: MethodChannel.Result) {
        if (!on) {
            link.config.alwaysOn = false
            // TA還浮著的話服務留著，只是不再擋手機睡覺。
            if (link.config.floating) runCatching { XlAlwaysOnService.start(context) } else XlAlwaysOnService.stop(context)
            XlWorker.watch(context, false)
            stateChanged()
            return result.success(null)
        }
        requestNotifications {
            result.success(if (!XlNotification.available(context)) "permission" else try {
                link.config.alwaysOn = true
                XlAlwaysOnService.start(context)
                XlWorker.watch(context, true)
                null
            } catch (error: Exception) {
                link.config.alwaysOn = false
                error.javaClass.simpleName
            })
            stateChanged()
        }
    }

    /** 解除配對前開著「一直連著」：重新配對好就接著連。 */
    private fun resume() {
        if (!link.config.stays) return
        runCatching { XlAlwaysOnService.start(context) }
        if (link.config.alwaysOn) XlWorker.watch(context, true)
    }

    /** 叫TA浮出來，或收起來。還沒給「顯示在其他應用程式上層」時先開那一頁，回來有給就接著開。回傳是不是還在等他給。 */
    private fun setFloat(on: Boolean): Boolean {
        floatAfter = false
        if (on && !Settings.canDrawOverlays(context)) {
            floatAfter = open(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:${context.packageName}"))) == true
            return true
        }
        turnFloat(context, on)
        return false
    }

    /** 只有他自己按了才問。問過被拒絕的，系統不會再跳，畫面上有一列可以打開設定。 */
    private fun requestNotifications(then: () -> Unit) {
        val host = activity?.activity
        if (Build.VERSION.SDK_INT < 33 || XlNotification.allowed(context) || host == null || afterPermission != null) {
            return then()
        }
        afterPermission = then
        host.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), PERMISSION)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray): Boolean {
        if (requestCode != PERMISSION) return false
        finishPermission()
        return true
    }

    /** 換好外觀：畫面上的和浮著的都馬上換。 */
    private fun dressed() {
        XlFloat.dressed(context)
        stateChanged()
    }

    /** 通知和使用情況要到系統的那一頁開；相簿和行事曆是系統的詢問，之前按過「不允許」就改開這個 App 的設定頁。 */
    private fun allowPhone(what: String, result: MethodChannel.Result) {
        val host = activity?.activity
        val asks = when (what) {
            "photos" -> XlPhone.photoPermissions()
            "calendar" -> listOf(Manifest.permission.READ_CALENDAR)
            else -> emptyList()
        }
        fun page() { XlPhone.settings(context, what).firstOrNull { open(it) == true } }
        if (asks.isEmpty() || host == null || afterPermission != null) {
            page()
            return result.success(null)
        }
        fun given() = if (what == "photos") link.phone.canPhotos else link.phone.canCalendar
        val since = SystemClock.elapsedRealtime()
        afterPermission = {
            // 系統沒有真的問（之前按過兩次不允許）：一下子就回來，還是沒有。
            if (!given() && SystemClock.elapsedRealtime() - since < NOT_ASKED) page()
            result.success(null)
        }
        host.requestPermissions(asks.toTypedArray(), PERMISSION)
    }

    private fun finishPermission() {
        val then = afterPermission ?: return
        afterPermission = null
        then()
        stateChanged()
    }

    private fun openNotificationSettings() = open(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
        .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName))

    private fun batteryExempt() =
        context.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(context.packageName)

    /** 系統自己的對話框，由他按允許。不上 Google Play，所以沒有那邊的限制。 */
    @SuppressLint("BatteryLife")
    private fun requestBattery() = open(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
        Uri.parse("package:${context.packageName}")))
        ?: open(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))

    private fun share(text: String) = open(Intent.createChooser(
        Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text), null))

    private fun open(intent: Intent): Boolean? = try {
        val host = activity?.activity
        if (host == null) intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        (host ?: context).startActivity(intent)
        true
    } catch (_: Exception) { null }

    // ---- 推給畫面 ----

    override fun onListen(arguments: Any?, events: EventChannel.EventSink) {
        sink = events
        while (waiting.isNotEmpty()) events.success(waiting.removeFirst())
    }

    override fun onCancel(arguments: Any?) { sink = null }

    override fun messagesChanged() { main.post { sink?.success(mapOf("type" to "messages")) } }

    override fun stateChanged() { main.post { sink?.success(mapOf("type" to "state") + state()) } }

    override fun viewChanged(value: Json) {
        main.post { sink?.success(mapOf("type" to "view", "value" to JSONObjectUtils.toJSONString(value))) }
    }

    override fun fileMoved(sha256: String, got: Long, size: Long) {
        main.post { sink?.success(mapOf("type" to "file", "sha256" to sha256, "got" to got, "size" to size)) }
    }

    override fun sending(key: String, sent: Long, size: Long) {
        main.post { sink?.success(mapOf("type" to "sending", "key" to key, "sent" to sent, "size" to size)) }
    }

    private fun push(event: Map<String, Any?>) {
        val to = sink
        if (to != null) to.success(event) else waiting.addLast(event)
    }

    // ---- 點通知、打開連結 ----

    override fun onNewIntent(intent: Intent): Boolean {
        val key = intent.getStringExtra(XlNotification.OPEN_KEY)
        val uri = intent.data
        when {
            key != null -> push(mapOf("type" to "open", "key" to key))
            intent.action == ShareActivity.ACTION -> shared(intent)
            uri?.scheme != "buddy" -> return false
            uri.host == "pair" -> push(mapOf("type" to "pair", "link" to uri.toString()))
            uri.host == "addr" -> scope.launch(Dispatchers.IO) { link.openAddress(uri.getQueryParameter("t").orEmpty()) }
        }
        // 畫面重建時不要再做一次。
        intent.removeExtra(XlNotification.OPEN_KEY)
        intent.data = null
        if (intent.action == ShareActivity.ACTION) intent.action = Intent.ACTION_MAIN
        return true
    }

    /** 別的 App 分享來的：問好名字交給輸入框，檔案等輸入框來收。 */
    private fun shared(intent: Intent) {
        val text = ShareActivity.textOf(intent)
        val streams = ShareActivity.streamsOf(intent)
        val type = intent.type.takeIf { streams.size == 1 }
        if (text.isEmpty() && streams.isEmpty()) return
        scope.launch {
            val files = withContext(Dispatchers.IO) {
                streams.map { uri ->
                    // 問自己的檔案叫什麼也不要：收的時候會講讀不到。
                    if (!XlIncoming.readable(uri, context.packageName)) return@map mapOf("source" to "content:", "name" to "檔案")
                    val one = XlIncoming(context, uri)
                    val mime = one.mime(type)
                    mapOf("source" to uri.toString(), "name" to one.name(mime), "mime" to mime)
                }
            }
            push(mapOf("type" to "shared", "text" to text, "files" to files))
        }
    }

    override fun onAttachedToActivity(binding: ActivityPluginBinding) {
        onReattachedToActivityForConfigChanges(binding)
        val intent = binding.activity.intent ?: return
        // 從「最近使用的 App」回來時系統會給同一個舊 intent，不算點了一次。
        if (intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY == 0) onNewIntent(intent)
    }

    override fun onReattachedToActivityForConfigChanges(binding: ActivityPluginBinding) {
        activity = binding
        binding.addRequestPermissionsResultListener(this)
        binding.addOnNewIntentListener(this)
    }

    override fun onDetachedFromActivityForConfigChanges() {
        activity?.removeRequestPermissionsResultListener(this)
        activity?.removeOnNewIntentListener(this)
        activity = null
    }

    override fun onDetachedFromActivity() {
        onDetachedFromActivityForConfigChanges()
        finishPermission()
    }

    companion object {
        private const val NOT_ASKED = 400L
        private const val PERMISSION = 0x584c

        /** 他去給懸浮權限了，回來就開。 */
        private var floatAfter = false

        private fun turnFloat(context: Context, on: Boolean) {
            val link = XlLink.get(context)
            if (link.config.floating != on) link.note(if (on) "float" else "float_off")
            XlFloat.turn(context, link, on)
        }

        /** App 就在眼前。 */
        val inApp: Boolean get() = screens.isNotEmpty()

        /** 正在顯示的畫面。別的視窗蓋著時點連結，系統會多開一個；舊的退場時新的還在，全部離開才算離開。 */
        private val screens = mutableSetOf<Any>()

        /** 記下 [screen] 出現或離開，回傳還有沒有畫面在。只在主執行緒用。 */
        internal fun onScreen(screen: Any, on: Boolean): Boolean {
            if (on) screens.add(screen) else screens.remove(screen)
            return screens.isNotEmpty()
        }

        /** [screen] 說的「有沒有在看」算不算：它正在顯示，或已經沒有別的畫面。 */
        internal fun speaks(screen: Any?) = screens.isEmpty() || screen in screens

        /** 畫面出現和離開。出現時連線；服務沒在跑而他有開「一直連著」就補開。 */
        fun shown(activity: Activity, on: Boolean) {
            val app = activity.applicationContext
            val link = XlLink.get(app)
            val any = onScreen(activity, on)
            link.hold("screen", any)
            XlFloat.refresh(app)
            if (!any) return link.leave { XlWorker.whenOnline(app) }
            if (!on) return
            if (floatAfter) {
                floatAfter = false
                if (Settings.canDrawOverlays(app)) runCatching { turnFloat(app, true) }
            }
            if (link.config.stays && link.paired && !XlAlwaysOnService.running) runCatching { XlAlwaysOnService.start(app) }
        }

        /** 畫面又在最前面：他可能剛改完通知或省電。省電那個小視窗只是蓋在上面，畫面沒有離開過，所以不能等 [shown]。 */
        fun front(activity: Activity) {
            val app = activity.applicationContext
            XlLink.get(app).listeners.forEach { it.stateChanged() }
            XlUpdater.get(app).back({ runCatching { activity.startActivity(it) }.isSuccess }, { activity })
        }
    }
}
