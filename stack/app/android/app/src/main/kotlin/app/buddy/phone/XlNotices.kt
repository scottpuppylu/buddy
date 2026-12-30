// 讀別的 App 的通知，搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go/tree/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/companion
// NoticeListener.kt 和 NoticeInbox.kt，commit da15c4d81。改動：有驗證碼的整則照給、只遮那串數字（DSH 整則丟掉）；來電和鬧鐘也收；
// 不分等級、鎖著也收（畫面上不顯示）；兩秒送一批到他自己的電腦（DSH 放在手機裡等模型看）；一則訊息重複貼只收一次。
package app.buddy.phone

import android.app.Notification
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat
import java.security.MessageDigest

/**
 * 他手機收到的通知，送給他電腦上的TA。只看，不替他回、不替他關。
 * Discord 那則「連線換了網址」裡有給這支手機的新網址時，自己接回來，那一則不送。
 */
class XlNotices : NotificationListenerService() {
    private val link by lazy { XlLink.get(this) }
    private val main = Handler(Looper.getMainLooper())
    private val batch = ArrayList<Json>()
    private var hidden = 0

    /** 還在通知列上的，最後一次看到的字。同一則又貼一次就不再送。 */
    private val shown = HashMap<String, String>()

    override fun onListenerConnected() {
        val upto = link.config.noticeUpto
        try {
            activeNotifications?.sortedBy { it.postTime }?.forEach { read(it, old = it.postTime <= upto) }
        } catch (_: SecurityException) { }
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) = read(sbn)

    override fun onNotificationRemoved(sbn: StatusBarNotification) { shown.remove(sbn.key) }

    override fun onDestroy() {
        flush()
        super.onDestroy()
    }

    /** [old] 是上次就讀過的。換網址不管讀過沒、也不管他有沒有關掉給TA看：這只在手機裡用，不送出去。 */
    private fun read(sbn: StatusBarNotification, old: Boolean = false) {
        if (sbn.user != Process.myUserHandle() || !link.paired) return
        try {
            val mine = if (sbn.packageName in DISCORD) link.noticed(tokens(sbn.notification)) { XlWorker.whenOnline(this) } else emptySet()
            // 用掉的也算讀過：之後又換了網址、監聽重接時，它的號碼變舊了，不能當成一般通知補送。
            if (mine.isNotEmpty()) link.config.noticeUpto = maxOf(link.config.noticeUpto, sbn.postTime)
            if (old || link.phone.skips(sbn.packageName)) return
            val notice = notice(sbn.notification, mine) ?: return
            if (sbn.notification.flags and Notification.FLAG_GROUP_SUMMARY != 0 && hasChildren(sbn)) return
            val (title, text) = notice
            if (shown.put(sbn.key, "$title\n$text") == "$title\n$text") return
            val clean = XlNoticeCode.mask(title, text)
            hidden += clean.count
            batch += mapOf("kind" to "notice", "id" to id(sbn, clean), "at" to sbn.postTime / 1000, "pkg" to sbn.packageName,
                "app" to link.phone.label(sbn.packageName).take(40), "title" to clean.title, "text" to clean.text)
            link.config.noticeUpto = maxOf(link.config.noticeUpto, sbn.postTime)
        } catch (_: RuntimeException) {
            // 別的 App 給的東西讀不懂，跳過那一則。
            return
        }
        main.removeCallbacks(send)
        if (batch.size >= MOST) flush() else main.postDelayed(send, WAIT)
    }

    /** 一整組的摘要（「3 則新訊息」）：底下每一則都另外收到了，就不收。 */
    private fun hasChildren(sbn: StatusBarNotification) = sbn.isGroup && activeNotifications.orEmpty().any {
        it.packageName == sbn.packageName && it.groupKey == sbn.groupKey && it.key != sbn.key }

    private val send = Runnable(::flush)

    private fun flush() {
        if (batch.isEmpty()) return
        link.notices(batch.toList(), hidden)
        batch.clear()
        hidden = 0
    }

    companion object {
        private const val WAIT = 2_000L
        private const val MOST = 40
        private const val TITLE = 120
        private const val TEXT = 600

        /** 這幾種不是「有人找他」：播放中、導航、進度、計時、常駐。 */
        private val SKIP = setOf(Notification.CATEGORY_TRANSPORT, Notification.CATEGORY_NAVIGATION, Notification.CATEGORY_PROGRESS,
            Notification.CATEGORY_SERVICE, "stopwatch")

        /** 他的電腦用 Discord 傳更新連結，只看這幾個。 */
        private val DISCORD = setOf("com.discord", "com.discord.ptb", "com.discord.canary")

        /** 通知裡每一串更新連結，從原文拿：[notice] 只留最後一則，而且會切短。 */
        private fun tokens(notification: Notification): List<String> {
            val extras = notification.extras ?: return emptyList()
            val talk = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(notification)
            return (listOf(Notification.EXTRA_TITLE, Notification.EXTRA_TEXT, Notification.EXTRA_BIG_TEXT).map(extras::getCharSequence) +
                extras.getCharSequenceArray(Notification.EXTRA_TEXT_LINES).orEmpty() +
                (talk?.messages.orEmpty() + talk?.historicMessages.orEmpty()).map { it.text })
                .flatMap { XlAddress.tokens("$it") }.distinct()
        }

        /** (標題, 內文)；不是給人看的那種，或沒有字，回 null。[mine] 是換網址用掉的那幾串，那一則也回 null；其他的只把那串拿掉。 */
        @Suppress("DEPRECATION")
        internal fun notice(notification: Notification, mine: Set<String> = emptySet()): Pair<String, String>? {
            val call = notification.category == Notification.CATEGORY_CALL
            val stuck = Notification.FLAG_ONGOING_EVENT or Notification.FLAG_FOREGROUND_SERVICE
            if (notification.category in SKIP || !call && notification.flags and stuck != 0) return null
            val extras = notification.extras ?: return null
            if (extras.getInt(Notification.EXTRA_PROGRESS_MAX) > 0 || extras.getBoolean(Notification.EXTRA_PROGRESS_INDETERMINATE) ||
                extras.containsKey(Notification.EXTRA_MEDIA_SESSION) || extras.getBoolean(Notification.EXTRA_CHRONOMETER_COUNT_DOWN)) return null
            fun field(name: String) = extras.getCharSequence(name)?.toString()?.trim()?.ifEmpty { null }
            val title = field(Notification.EXTRA_CONVERSATION_TITLE) ?: field(Notification.EXTRA_TITLE_BIG) ?: field(Notification.EXTRA_TITLE)
            val text = field(Notification.EXTRA_BIG_TEXT)
                ?: extras.getCharSequenceArray(Notification.EXTRA_TEXT_LINES)?.joinToString("\n")?.trim()?.ifEmpty { null }
                ?: field(Notification.EXTRA_TEXT)
            // 群組的標題是群組名稱，誰說的在那一則訊息裡。
            val talk = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(notification)?.takeIf { it.isGroupConversation }?.messages?.lastOrNull()
            val said = talk?.text?.let { words -> talk.person?.name?.let { "$it：$words" } ?: "$words" } ?: text
            if (title == null && said == null) return null
            if (XlAddress.tokens("$title\n$said").any(mine::contains)) return null
            return XlAddress.hide(title.orEmpty()).take(TITLE) to XlAddress.hide(said.orEmpty()).take(TEXT)
        }

        private fun id(sbn: StatusBarNotification, clean: XlNoticeCode.Clean) = MessageDigest.getInstance("SHA-256")
            .digest("${sbn.key}\u0000${sbn.postTime}\u0000${clean.title}\u0000${clean.text}".toByteArray())
            .take(16).joinToString("") { "%02x".format(it) }
    }
}
