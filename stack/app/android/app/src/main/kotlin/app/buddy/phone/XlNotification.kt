// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT
// 搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-Go
// app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/companion/CompanionConversationNotification.kt，commit b3922cc8（通知上回覆的按鈕 da15c4d81）。
// 改動：常駐和訊息拆成兩個頻道、兩張通知；內容從手機 DB 的未讀來，不再從通知讀回；拿掉提醒和畫面監看；回覆交給廣播，不靠常駐服務；
// 用 androidx.core 的 NotificationCompat。
package app.buddy.phone

import android.Manifest
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.Person
import androidx.core.app.RemoteInput
import androidx.core.content.ContextCompat
import androidx.core.graphics.drawable.IconCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import org.json.JSONObject

object XlNotification {
    const val RESIDENT_ID = 1
    const val MESSAGE_ID = 2
    const val SYSTEM_ID = 3
    private const val UPDATED_ID = 4
    private const val UPDATED_MS = 600_000L
    const val RESIDENT_CHANNEL = "link"
    const val MESSAGE_CHANNEL = "message"
    const val SYSTEM_CHANNEL = "system"
    const val OPEN_KEY = "xl.open"
    private const val REPLIED_MS = 5000L

    private fun manager(context: Context) = context.getSystemService(NotificationManager::class.java)

    fun allowed(context: Context): Boolean = manager(context).areNotificationsEnabled() &&
        (Build.VERSION.SDK_INT < 33 ||
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)

    /** 常駐那一個頻道被關掉時，服務沒有東西可以給人看，就不跑。 */
    fun available(context: Context): Boolean = allowed(context) &&
        manager(context).getNotificationChannel(RESIDENT_CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE

    /** 常駐的靜音，TA傳訊息的會響。聲音和要不要跳出來，之後由他在系統設定裡改。 */
    private fun channels(context: Context) = manager(context).createNotificationChannels(listOf(
        NotificationChannel(RESIDENT_CHANNEL, context.getString(R.string.channel_link), NotificationManager.IMPORTANCE_LOW)
            .apply { setShowBadge(false) },
        NotificationChannel(MESSAGE_CHANNEL, context.getString(R.string.channel_message), NotificationManager.IMPORTANCE_HIGH)
            .apply { lockscreenVisibility = Notification.VISIBILITY_PRIVATE },
        // 看得到，不出聲、不跳出來。
        NotificationChannel(SYSTEM_CHANNEL, context.getString(R.string.channel_system), NotificationManager.IMPORTANCE_LOW)
            .apply { lockscreenVisibility = Notification.VISIBILITY_PRIVATE },
    ))

    private fun builder(context: Context, channel: String): NotificationCompat.Builder {
        channels(context)
        return NotificationCompat.Builder(context, channel).setSmallIcon(R.drawable.ic_stat_buddy)
            .setColor(ContextCompat.getColor(context, R.color.brand))
    }

    private fun open(context: Context, key: String?): PendingIntent =
        PendingIntent.getActivity(context, when (key) { null -> RESIDENT_ID; SYSTEM_CHANNEL -> SYSTEM_ID; else -> MESSAGE_ID },
            Intent(context, MainActivity::class.java)
                .apply { if (key != null) putExtra(OPEN_KEY, key) }
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    // ---- 常駐 ----

    /** 連著的時候寫 [her] 現在在做什麼；連線有問題先講連線。 */
    fun resident(context: Context, status: XlStatus, her: String = "", floating: Boolean = false): Notification = builder(context, RESIDENT_CHANNEL)
        .setContentTitle(Character.load(context).name)
        .setContentText(when (status) {
            XlStatus.OFFLINE -> context.getString(R.string.link_offline)
            XlStatus.REJECTED -> context.getString(R.string.link_rejected)
            else -> her.ifEmpty { context.getString(if (floating) R.string.pet_on else R.string.link_on) }
        })
        .setContentIntent(open(context, null))
        .setOngoing(true).setShowWhen(false).setSilent(true)
        .setPriority(NotificationCompat.PRIORITY_LOW)
        .setCategory(NotificationCompat.CATEGORY_SERVICE).build()

    fun fallback(context: Context): Notification = builder(context, RESIDENT_CHANNEL)
        .setContentTitle(context.getString(R.string.link_on)).setOngoing(true).build()

    fun showResident(context: Context, status: XlStatus, her: String = "", floating: Boolean = false) {
        if (available(context)) manager(context).notify(RESIDENT_ID, resident(context, status, her, floating))
    }

    /** App 自己更新完會被系統關掉，他人在桌面：點這張就回來。 */
    fun updated(context: Context) {
        if (!allowed(context)) return
        val version = context.packageManager.getPackageInfo(context.packageName, 0).versionName
        manager(context).notify(UPDATED_ID, builder(context, MESSAGE_CHANNEL)
            .setContentTitle(context.getString(R.string.updated, version)).setContentText(context.getString(R.string.updated_open, Character.load(context).name))
            .setContentIntent(open(context, null)).setAutoCancel(true).setTimeoutAfter(UPDATED_MS)
            .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_STATUS).build())
    }

    // ---- 訊息 ----

    /** [alert] 是有新的來了；不是的話只重畫還留在通知列的那一張，被他滑掉的不再放回去。[quiet]：他說現在別吵，照放不出聲。 */
    fun messages(context: Context, unread: List<XlMessage>, alert: Boolean, quiet: Boolean = false) {
        if (unread.isEmpty()) return manager(context).cancel(MESSAGE_ID)
        if (!allowed(context)) return
        if (!alert && manager(context).activeNotifications.none { it.id == MESSAGE_ID }) return
        manager(context).notify(MESSAGE_ID, render(context, unread, alert, hidden(context), quiet = quiet))
    }

    /** 他回了一句：不重畫的話系統的「傳送中」會一直轉。讓他看到送出的那句，過幾秒自己收掉。 */
    fun replied(context: Context, lines: List<XlMessage>) {
        if (lines.isEmpty() || !allowed(context) || manager(context).activeNotifications.none { it.id == MESSAGE_ID }) {
            return manager(context).cancel(MESSAGE_ID)
        }
        manager(context).notify(MESSAGE_ID, render(context, lines, alert = false, hidden(context), REPLIED_MS))
    }

    /** 只放回覆。「照這樣做」一定要打開 App、過了解鎖才能按，不放上通知。 */
    private fun reply(context: Context, lines: List<XlMessage>): NotificationCompat.Action {
        val label = context.getString(R.string.reply)
        // 系統要把他打的字放進來，所以這個不能是 IMMUTABLE；對象寫死是自己的 Receiver。
        val mutable = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
        val intent = Intent(context, XlReplyReceiver::class.java)
            .putExtra(XlReplyReceiver.UPTO, lines.maxOf { it.seq ?: 0 })
            .putExtra(XlReplyReceiver.SINCE, lines.first().at)
        return NotificationCompat.Action.Builder(R.drawable.ic_stat_buddy, label,
            PendingIntent.getBroadcast(context, MESSAGE_ID, intent, PendingIntent.FLAG_UPDATE_CURRENT or mutable))
            .addRemoteInput(RemoteInput.Builder(XlReplyReceiver.TEXT).setLabel(label).build())
            .setSemanticAction(NotificationCompat.Action.SEMANTIC_ACTION_REPLY)
            .setShowsUserInterface(false).setAuthenticationRequired(true).build()
    }

    private fun hidden(context: Context): Boolean =
        context.getSystemService(KeyguardManager::class.java).isKeyguardLocked ||
            !context.getSystemService(PowerManager::class.java).isInteractive

    internal fun render(context: Context, unread: List<XlMessage>, alert: Boolean, hidden: Boolean, closeAfter: Long = 0,
        quiet: Boolean = false): Notification {
        val character = Character.load(context)
        fun base() = builder(context, MESSAGE_CHANNEL).setContentTitle(character.name)
            .setContentText(context.getString(R.string.message_hidden))
            .setWhen(unread.last().at * 1000).setShowWhen(true)
        val builder = base()
            .setContentIntent(open(context, unread.last().key)).setAutoCancel(true)
            .setOnlyAlertOnce(!alert).setSilent(quiet)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(base().build())
        character.picture?.let(builder::setLargeIcon)
        // 大多數手機的鎖定畫面預設會顯示內容，所以鎖著的時候連本體都不放內容。
        // 沒有訊息的 MessagingStyle 會讓系統退件，空的在外面就擋掉了。
        if (!hidden) {
            val her = Person.Builder().setName(character.name)
                .apply { character.picture?.let { setIcon(IconCompat.createWithBitmap(it)) } }.build()
            val style = NotificationCompat.MessagingStyle(Person.Builder().setName(context.getString(R.string.me)).build())
            for (line in unread) style.addMessage(line.gist(), line.at * 1000, her.takeIf { line.role == "her" })
            builder.setContentText(unread.last().gist()).setStyle(style).addAction(reply(context, unread))
            if (closeAfter > 0) builder.setTimeoutAfter(closeAfter)
        }
        return builder.build()
    }

    // ---- 系統通知 ----

    /** 備份、花費、更新這些。看過（[unseen] 是空的）就收掉；鎖著時只說有。 */
    fun system(context: Context, unseen: List<XlMessage>, alert: Boolean) {
        if (unseen.isEmpty()) return manager(context).cancel(SYSTEM_ID)
        if (!allowed(context)) return
        if (!alert && manager(context).activeNotifications.none { it.id == SYSTEM_ID }) return
        val name = context.getString(R.string.channel_system)
        val words = context.getString(R.string.system_hidden)
        val builder = builder(context, SYSTEM_CHANNEL).setContentTitle(name).setContentText(words)
            .setWhen(unseen.last().at * 1000).setShowWhen(true)
            .setContentIntent(open(context, SYSTEM_CHANNEL)).setAutoCancel(true).setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW).setCategory(NotificationCompat.CATEGORY_STATUS)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(builder(context, SYSTEM_CHANNEL).setContentTitle(name).setContentText(words).build())
        if (!hidden(context)) builder.setContentText(unseen.last().gist()).setStyle(
            if (unseen.size == 1) NotificationCompat.BigTextStyle().bigText(unseen.last().gist())
            else NotificationCompat.InboxStyle().also { style -> unseen.reversed().forEach { style.addLine(it.gist()) } })
        manager(context).notify(SYSTEM_ID, builder.build())
    }

    /** 螢幕關掉就把內容收起來，解鎖後放回來，都不出聲。 */
    fun watchScreen(context: Context, link: XlLink) {
        val scope = CoroutineScope(Dispatchers.IO)
        ContextCompat.registerReceiver(context, object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                scope.launch { link.notifyUnread(alert = false) }
                if (intent.action == Intent.ACTION_USER_PRESENT) XlRoomWidget.refresh(context)
            }
        }, IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_SCREEN_ON)
            addAction(Intent.ACTION_USER_PRESENT)
        }, ContextCompat.RECEIVER_NOT_EXPORTED)
    }

    /** 通知上的名字和圖：名字是配對來的，還沒配對是安裝檔的；圖用畫面那一份 `assets/characters/<id>/character.json`。 */
    class Character(val id: String, val name: String, val picture: Bitmap?) {
        companion object {
            @Volatile private var cached: Character? = null

            fun load(context: Context): Character = file(context).let { one ->
                XlConfig.herName(context).let { if (it.isEmpty() || it == one.name) one else Character(one.id, it, one.picture) }
            }

            private fun file(context: Context): Character {
                val id = XlConfig.character(context)
                cached?.let { if (it.id == id) return it }
                val folder = "flutter_assets/assets/characters/$id"
                val json = try {
                    JSONObject(context.assets.open("$folder/character.json").bufferedReader().use { it.readText() })
                } catch (_: Exception) { JSONObject() }
                val picture = try {
                    context.assets.open("$folder/${json.getString("notification")}").use(BitmapFactory::decodeStream)
                } catch (_: Exception) { null }
                return Character(id, context.getString(R.string.app_name), picture)
                    .also { cached = it }
            }
        }
    }
}
