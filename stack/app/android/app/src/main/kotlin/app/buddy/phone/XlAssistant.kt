// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/companion/CompanionAssistant.kt
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: she comes up over the page (XlFloat), the app only when
// that is not allowed; no microphone and no dictation; the page's text goes along as a file he can see; also takes the picture for 「截圖問」.
package app.buddy.phone

import android.app.Activity
import android.app.KeyguardManager
import android.app.assist.AssistContent
import android.app.assist.AssistStructure
import android.content.ActivityNotFoundException
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.speech.RecognitionService
import android.speech.SpeechRecognizer
import android.text.InputType
import android.view.View
import android.view.WindowManager
import androidx.core.content.edit
import app.buddy.phone.pet.XlFloat

/** 設成手機助理：長按電源鍵、從角落滑，就叫TA出來。 */
object XlAssistant {
    private fun prefs(context: Context) = context.getSharedPreferences("assistant", Context.MODE_PRIVATE)

    /** 「帶這一頁文字」。預設關。 */
    fun sharePage(context: Context): Boolean = prefs(context).getBoolean("share_page", false)
    fun setSharePage(context: Context, on: Boolean) = prefs(context).edit { putBoolean("share_page", on) }

    /** 舊的 Android 換助理時會連系統的語音輸入一起換掉，他別的 App 就不能用講的打字了，所以 12 以上才有。 */
    val available: Boolean get() = Build.VERSION.SDK_INT >= 31

    fun selected(context: Context): Boolean =
        available && VoiceInteractionService.isActiveService(context, ComponentName(context, XlAssistantService::class.java))

    /** 系統選助理的那一頁。 */
    fun openSettings(context: Context): Boolean {
        for (action in listOf(Settings.ACTION_VOICE_INPUT_SETTINGS, Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS)) {
            try {
                context.startActivity(Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                return true
            } catch (_: ActivityNotFoundException) {
                // Some OEMs expose only the general default-apps page.
            }
        }
        return false
    }

    /** 叫TA出來。蓋在現在這一頁上；沒有懸浮權限、還沒配對，或 App 就在眼前時，[open] 要開的畫面。 */
    fun summon(context: Context, page: String?, open: (Intent) -> Unit) {
        val link = XlLink.get(context)
        link.note("summon")
        if (link.paired && !XlLinkPlugin.inApp && XlFloat.get(context).call(page)) return
        open(Intent(context, MainActivity::class.java).apply {
            if (page == null) putExtra(XlNotification.OPEN_KEY, XlFloat.CHAT)
            else setAction(ShareActivity.ACTION).putExtra(Intent.EXTRA_TEXT, page)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        })
    }

    /** 這一頁看得到的字。密碼和正在打的字都跳過。 */
    fun visibleText(structure: AssistStructure?, own: String): String? {
        structure ?: return null
        val source = structure.activityComponent?.packageName ?: return null
        if (source == own) return null
        val queue = ArrayDeque<AssistStructure.ViewNode>()
        for (index in 0 until structure.windowNodeCount) queue.addLast(structure.getWindowNodeAt(index).rootViewNode)
        val lines = linkedSetOf<String>()
        var length = 0
        repeat(300) {
            val node = queue.removeFirstOrNull() ?: return lines.joinToString("\n").takeIf(String::isNotBlank)
            // Skip editable text as well as passwords: a draft may contain a code or private text.
            if (!readable(node.visibility, node.isAssistBlocked, node.inputType, node.className)) return@repeat
            val text = (node.text ?: node.contentDescription)?.toString()?.trim()?.take(400)
            if (!text.isNullOrBlank() && lines.add(text)) length += text.length + 1
            if (length >= 2_000) return lines.joinToString("\n").take(2_000)
            for (index in 0 until node.childCount) queue.addLast(node.getChildAt(index))
        }
        return lines.joinToString("\n").takeIf(String::isNotBlank)
    }

    internal fun readable(visibility: Int, blocked: Boolean, inputType: Int, className: String?): Boolean =
        visibility == View.VISIBLE && !blocked && inputType == InputType.TYPE_NULL && className?.endsWith("EditText") != true
}

class XlAssistantService : VoiceInteractionService() {
    override fun onReady() {
        super.onReady()
        instance = this
        // 平常叫TA出來用不到截圖，就不讓系統截。
        setDisabledShowContext(VoiceInteractionSession.SHOW_WITH_SCREENSHOT)
    }

    override fun onShutdown() {
        instance = null
        super.onShutdown()
    }

    override fun onLaunchVoiceAssistFromKeyguard() {
        startActivity(XlAssistantUnlockActivity.intent(this).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    companion object {
        const val SHOT = "shot"
        private var instance: XlAssistantService? = null

        /** TA是助理時，「截圖問」由系統直接給一張，不用每次問。 */
        fun shoot(): Boolean {
            val service = instance ?: return false
            return try {
                service.setDisabledShowContext(0)
                // 只要圖的話系統不給，要連那一頁的結構一起要；結構拿到就丟（awaitingPage 是關的）。
                service.showSession(Bundle().apply { putBoolean(SHOT, true) },
                    VoiceInteractionSession.SHOW_WITH_ASSIST or VoiceInteractionSession.SHOW_WITH_SCREENSHOT)
                true
            } catch (_: Exception) {
                service.setDisabledShowContext(VoiceInteractionSession.SHOW_WITH_SCREENSHOT)
                false
            }
        }

        fun shotOver() { instance?.setDisabledShowContext(VoiceInteractionSession.SHOW_WITH_SCREENSHOT) }
    }
}

class XlAssistantSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = XlAssistantSession(this)
}

/** A voice-interaction window is unnecessary: she comes up in her own. */
private class XlAssistantSession(context: Context) : VoiceInteractionSession(context) {
    private val main = Handler(Looper.getMainLooper())
    private var awaitingPage = false
    private var awaitingShot = false
    private var foregroundActivities: List<ComponentName> = emptyList()
    private val openWithoutPage = Runnable { deliver(null) }
    private val withoutShot = Runnable { shot(null) }

    override fun onCreate() {
        super.onCreate()
        setUiEnabled(false)
    }

    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        main.removeCallbacksAndMessages(null)
        awaitingPage = false
        awaitingShot = args?.getBoolean(XlAssistantService.SHOT) == true
        if (awaitingShot) {
            main.postDelayed(withoutShot, 2_000)
        } else if (context.getSystemService(KeyguardManager::class.java).isDeviceLocked) {
            startAssistantActivity(XlAssistantUnlockActivity.intent(context))
        } else if (showFlags and SHOW_WITH_ASSIST != 0 && XlAssistant.sharePage(context)) {
            foregroundActivities = if (Build.VERSION.SDK_INT >= 35)
                args?.getParcelableArrayList(KEY_FOREGROUND_ACTIVITIES, ComponentName::class.java).orEmpty()
            else emptyList()
            awaitingPage = true
            // System assist data may be withheld.
            main.postDelayed(openWithoutPage, 600)
        } else {
            summon(null)
        }
    }

    override fun onHandleAssist(state: AssistState) {
        if (!awaitingPage || !state.isFocused) return
        val structure = state.assistStructure
        if (structure != null && foregroundActivities.isNotEmpty() &&
            structure.activityComponent !in foregroundActivities) return
        deliver(XlAssistant.visibleText(structure, context.packageName))
    }

    @Suppress("DEPRECATION", "OVERRIDE_DEPRECATION")
    override fun onHandleAssist(data: Bundle?, structure: AssistStructure?, content: AssistContent?) = Unit

    override fun onHandleScreenshot(screenshot: Bitmap?) {
        if (awaitingShot) shot(screenshot)
    }

    private fun deliver(page: String?) {
        if (!awaitingPage) return
        awaitingPage = false
        main.removeCallbacks(openWithoutPage)
        summon(page)
    }

    private fun summon(page: String?) {
        // 系統把助理開的畫面放進另一份工作，直接開會多出第二個 App；先經過一頁沒畫面的，再回到原本那一個。
        XlAssistant.summon(context, page) { startAssistantActivity(XlAssistantUnlockActivity.intent(context).putExtra(XlAssistantUnlockActivity.OPEN, it)) }
        hide()
    }

    private fun shot(picture: Bitmap?) {
        if (!awaitingShot) return
        awaitingShot = false
        main.removeCallbacks(withoutShot)
        XlAssistantService.shotOver()
        hide()
        // 系統給的是硬體點陣圖，先複製成一般的才存得下來；沒給就照一般的方式問他。
        val file = picture?.copy(Bitmap.Config.ARGB_8888, false)?.let { XlShot.save(context, it) }
        if (file != null) XlFloat.get(context).captured(file)
        else if (!XlShot.start(context)) XlFloat.get(context).captured(null)
    }

    override fun onHide() {
        awaitingPage = false
        main.removeCallbacks(openWithoutPage)
        super.onHide()
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        super.onDestroy()
    }
}

/** The person unlocks with Android's own prompt before she opens. With [OPEN], it only starts that screen. */
class XlAssistantUnlockActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        @Suppress("DEPRECATION") intent.getParcelableExtra<Intent>(OPEN)?.let {
            startActivity(it)
            return finish()
        }
        if (Build.VERSION.SDK_INT >= 27) setShowWhenLocked(true)
        else @Suppress("DEPRECATION") window.addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED)
        window.decorView.post {
            getSystemService(KeyguardManager::class.java)
                .requestDismissKeyguard(this, object : KeyguardManager.KeyguardDismissCallback() {
                    override fun onDismissSucceeded() {
                        XlAssistant.summon(this@XlAssistantUnlockActivity, null, ::startActivity)
                        finish()
                    }
                    override fun onDismissCancelled() = finish()
                    override fun onDismissError() = finish()
                })
        }
    }

    companion object {
        const val OPEN = "open"

        fun intent(context: Context) = Intent(context, XlAssistantUnlockActivity::class.java)
    }
}

/** 系統規定助理要附一個聽寫服務才認。TA沒有聽寫：別的 App 不會被導到這裡（見 [XlAssistant.available]），來了也只說沒有。 */
class XlAssistantRecognitionService : RecognitionService() {
    override fun onStartListening(recognizerIntent: Intent, listener: Callback) = listener.error(SpeechRecognizer.ERROR_CLIENT)
    override fun onStopListening(listener: Callback) = Unit
    override fun onCancel(listener: Callback) = Unit
}
