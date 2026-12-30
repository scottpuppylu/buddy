package app.buddy.phone

import android.app.Notification
import android.content.Context
import android.os.Looper
import android.os.Process
import android.os.UserHandle
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationCompat.BigTextStyle
import androidx.core.app.NotificationCompat.InboxStyle
import androidx.core.app.NotificationCompat.MessagingStyle
import androidx.core.app.Person
import androidx.room.Room
import androidx.work.WorkManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.time.Duration

/** 電腦重開換了網址：App 從 Discord 那則通知自己讀出新網址。真的 [XlNotices]，假的通知和電腦。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class AddressNoticeTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val pc = FakePc()
    private val db = Room.inMemoryDatabaseBuilder(context, XlDatabase::class.java).build()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var link: XlLink
    private val service = Robolectric.buildService(XlNotices::class.java).get()
    private var posted = 0
    private val fresh = "https://new-words-here.invalid"

    private fun instance(value: XlLink?) =
        XlLink::class.java.getDeclaredField("instance").apply { isAccessible = true }.set(null, value)

    @Before fun start() = runBlocking {
        pc.server.start()
        pc.about = pc.about + ("caps" to listOf("phone", "facts"))
        pc.ops["facts"] = { mapOf("ok" to true) }
        link = XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(), notify = { _, _ -> },
            scope = scope, retrySeconds = listOf(1, 1, 60))
        instance(link)
        assertNull(link.pair(pc.link()))
        link.hold("screen", true)
        eventually("知道有哪些功能") { "phone" in link.config.caps }
        link.config.move(pc.url, 5)
    }

    @After fun stop() {
        pc.hangs = 0
        instance(null)
        scope.cancel()
        pc.server.close()
        db.close()
    }

    // ---- 假的通知 ----

    private fun token(n: Long = 6, key: ByteArray = pc.key, device: String = pc.device, url: String = fresh) =
        XlEnvelope.seal(key, device, XlEnvelope.ADDRESS, "addr", "j", mapOf("url" to url, "n" to n))

    private fun words(vararg tokens: String) = "夥伴 App 的連線換了網址：\n" + tokens.joinToString("\n") { "$fresh/app/v1/open#$it" } + "\n通常會自己接回來。"

    private fun note(change: NotificationCompat.Builder.() -> Unit): Notification =
        NotificationCompat.Builder(context, "x").setSmallIcon(android.R.drawable.ic_menu_help).setContentTitle("#設定").apply(change).build()

    private fun note(text: String) = note { setContentText(text) }

    private fun talk(vararg said: String) = note {
        setStyle(MessagingStyle(Person.Builder().setName("我").build()).setConversationTitle("#設定").setGroupConversation(true).also { talk ->
            said.forEach { talk.addMessage(it, 1L, Person.Builder().setName("夥伴").build()) }
        })
    }

    @Suppress("DEPRECATION")
    private fun bar(note: Notification, pkg: String = DISCORD, user: UserHandle = Process.myUserHandle(), at: Long = System.currentTimeMillis() + ++posted) =
        StatusBarNotification(pkg, pkg, posted, null, 10_001, 1, 0, note, user, at)

    private fun post(note: Notification, pkg: String = DISCORD, user: UserHandle = Process.myUserHandle()) =
        service.onNotificationPosted(bar(note, pkg, user))

    /** 到現在為止送給電腦的通知；先送一則普通的墊底，它到了，前面的也都到了。 */
    private suspend fun sent(): List<String> {
        val end = "墊底 ${++posted}"
        post(note(end), "fake.line")
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofSeconds(3))
        eventually("送到") { pc.posts.any { end in "${it.second}" } }
        @Suppress("UNCHECKED_CAST")
        return pc.posts.filter { it.first == "facts" }.flatMap { it.second["items"] as List<Json> }
            .filter { it["kind"] == "notice" }.map { "${it["text"]}" }.filter { !it.startsWith("墊底") }
    }

    private fun assertMoved(why: String, n: Long = 6) {
        assertEquals(why, fresh to n, link.config.address to link.config.addressN)
        link.config.unmove()
    }

    /** 換回來再試下一種。號碼只增不減，所以直接改存的那格。 */
    private fun XlConfig.unmove() {
        context.getSharedPreferences("link", Context.MODE_PRIVATE).edit().putString("address", pc.url).putLong("address_n", 5).commit()
        link.retryNow()
    }

    private fun assertStayed(why: String) = assertEquals(why, pc.url to 5L, link.config.address to link.config.addressN)

    // ---- 換 ----

    @Test fun `the new address is read from any shape Discord may post, and that one is not told to her`() = runBlocking<Unit> {
        val long = "很長的一段。".repeat(101)   // Android 自己一欄只留 1024 字
        for ((why, note) in listOf(
            "一般" to note(words(token())),
            "展開才看得到" to note { setContentText("夥伴 App 的連線換了網址…"); setStyle(BigTextStyle().bigText(words(token()))) },
            "一行一行" to note { setStyle(InboxStyle().addLine("早安").addLine(words(token()))) },
            "對話樣式" to talk("早安", words(token())),
            "連結在 600 字之後" to note(long + words(token())),
            "好幾支手機的連結" to note(words(token(key = ByteArray(32) { 1 }, device = "d.OTHER"), token())),
            "後面又來一則" to talk(words(token()), "晚餐吃什麼"))) {
            post(note)
            assertMoved(why)
        }
        for (pkg in listOf("com.discord.ptb", "com.discord.canary")) { post(note(words(token())), pkg); assertMoved(pkg) }
        assertEquals("換網址的不送；同一串對話後面那則照送", listOf("夥伴：晚餐吃什麼"), sent())
    }

    @Test fun `forged, old, someone else's, cut, and other apps' links change nothing and are not logged as blocked`() = runBlocking<Unit> {
        val good = token()
        val bad = mapOf(
            "假的" to token(key = ByteArray(32) { 7 }),
            "改過的" to good.dropLast(4) + "AAAA",
            "舊的" to token(n = 4),
            "同號碼、別的網址" to token(n = 5),
            "別支手機的" to token(key = ByteArray(32) { 1 }, device = "d.OTHER"),
            "被切短" to good.take(good.length - 30),
            "不是 https" to token(url = "http://10.0.0.5"))
        for ((why, one) in bad) { post(note(words(one))); assertStayed(why) }
        for (pkg in listOf("com.discord.fake", "fake.line", "com.android.shell")) { post(note(words(good)), pkg); assertStayed(pkg) }
        val out = sent()
        assertEquals("照一般通知送", bad.size + 3, out.size)
        for (text in out) {
            assertTrue(text, "連線換了網址" in text && "/app/v1/open#［連結已拿掉］" in text)
            assertFalse(text, "eyJ" in text)
        }
        for (secret in bad.values + good) assertFalse("那串字不送出手機", pc.posts.any { secret.take(40) in "$it" })
        assertTrue(db.guards().batch("b").isEmpty())
    }

    @Test fun `what only looks like it goes to her word for word`() = runBlocking<Unit> {
        val plain = listOf("連線換了網址是什麼意思", "看這個 https://discord.com/open#general", "文件在 https://example.com/app/v1/open?tab=1#top",
            "https://example.com/app/v1/openings#eyJhbGciOiJkaXIi", "重開電腦了嗎")
        for (text in plain) post(note(text))
        assertEquals(plain, sent())
        assertStayed("沒有連結")
    }

    @Test fun `it works while he keeps Discord or everything from her, but only for this user and only when paired`() = runBlocking<Unit> {
        post(note(words(token())), user = UserHandle.getUserHandleForUid(1_010_001))
        assertStayed("別的使用者設定檔")
        link.config.phoneSkip = setOf(DISCORD)
        post(note(words(token())))
        assertMoved("不給TA看 Discord")
        post(note("Discord 上的普通一句"))
        assertEquals("照舊不送", emptyList<String>(), sent())
        link.config.phonePaused = true
        post(note(words(token())))
        assertMoved("整個暫停")
        link.unpair(clear = false)
        post(note(words(token())))
        assertEquals("", link.config.address)
    }

    @Test fun `one already in the shade is read when the listener starts, and the same one again is still not told`() = runBlocking<Unit> {
        WorkManager.initialize(context, androidx.work.Configuration.Builder().build())
        link.hold("screen", false)
        eventually("沒在連") { !link.connecting }
        val early = System.currentTimeMillis() - 60_000
        link.config.noticeUpto = early + 10
        shadowOf(service).addActiveNotification(bar(note("昨天讀過的"), at = early))
        shadowOf(service).addActiveNotification(bar(note(words(token())), at = early + 1))
        service.onListenerConnected()
        assertEquals(fresh to 6L, link.config.address to link.config.addressN)
        assertEquals("沒在連：交代有網路就連", 1, WorkManager.getInstance(context).getWorkInfosForUniqueWork("link-send").get().size)
        post(note(words(token())))
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofSeconds(3))
        Thread.sleep(300)
        assertNull("沒有要送給TA的", db.deeds().first())
    }

    @Test fun `one that was used stays used after the address changes again and the listener starts over`() = runBlocking<Unit> {
        val at = System.currentTimeMillis()
        for (n in 6L..7L) {
            val one = bar(note(words(token(n))), at = at + n)
            shadowOf(service).addActiveNotification(one)
            service.onNotificationPosted(one)
        }
        shadowOf(service).addActiveNotification(bar(note("之後普通的一句"), at = at + 8))
        assertEquals(7L, link.config.addressN)
        link.config.unmove()
        context.getSharedPreferences("link", Context.MODE_PRIVATE).edit().putLong("address_n", 7).commit()   // 連得上假電腦，號碼照舊
        service.onListenerConnected()
        assertEquals(listOf("之後普通的一句"), sent())
    }

    private companion object { const val DISCORD = "com.discord" }
}
