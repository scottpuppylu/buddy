package app.buddy.phone

import android.content.Context
import android.net.ConnectivityManager
import androidx.room.Room
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.util.concurrent.CopyOnWriteArrayList

class PlainVault : XlVault {
    override fun wrap(key: ByteArray) = key.reversedArray()
    override fun unwrap(box: ByteArray) = box.reversedArray()
    override fun forget() = Unit
}

/** 等到 [what] 成立，最多 [seconds] 秒。 */
suspend fun eventually(name: String, seconds: Int = 15, what: suspend () -> Boolean) {
    repeat(seconds * 50) { if (what()) return; delay(20) }
    throw AssertionError("沒等到：$name")
}

/** 真的 SQLite、真的 HTTP、真的加解密；電腦是 FakePc。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class LinkTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val pc = FakePc()
    private val db = Room.inMemoryDatabaseBuilder(context, XlDatabase::class.java).build()
    private val alerts = CopyOnWriteArrayList<List<String>>()
    private val notes = CopyOnWriteArrayList<List<String>>()
    private val scopes = mutableListOf<CoroutineScope>()
    private lateinit var link: XlLink

    /** 同一支手機的 App 重新打開：DB 和設定留著，其他都是新的。 */
    private fun open(): XlLink {
        scopes.forEach { it.cancel() }
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO).also { scopes.add(it) }
        return XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(),
            notify = { unread, alert -> if (alert) alerts.add(unread.map { it.text }) },
            scope = scope, retrySeconds = listOf(1, 1, 1, 60), fileRetryMs = 5,
            notifySystem = { unseen, alert -> if (alert) notes.add(unseen.map { it.text }) }).also { link = it }
    }

    private fun paired(vararg more: String) = runBlocking {
        open()
        assertNull(link.pair(pc.link(*more, pc.url)))
        link.hold("screen", true)
        eventually("連上") { link.status == XlStatus.CONNECTED }
    }

    private suspend fun rows() = db.messages().newest(500).reversed()
    private suspend fun texts() = rows().map { it.text }

    @Before fun start() { pc.server.start(); open() }

    @After fun stop() {
        pc.hangs = 0   // 還掛著的收訊放掉，不然關不掉
        scopes.forEach { it.cancel() }
        pc.server.close()
        db.close()
    }

    @Test fun `pairing keeps the install id and only starts from now`() {
        pc.add("配對前的舊訊息")
        paired()
        assertEquals("夥伴", link.config.name)
        assertEquals(1L, link.config.lastSeq)
        runBlocking { assertEquals(emptyList<String>(), texts()) }
        val install = pc.pairs.single()["install"]
        assertEquals(install, open().config.install)
    }

    @Test fun `pairing tries every address and says why it failed`() = runBlocking<Unit> {
        assertNull(link.pair(pc.link("http://127.0.0.1:1", pc.url)))
        assertEquals(pc.url, link.config.address)
        assertEquals("link", link.pair("https://example.com/"))
        pc.status = 401
        assertEquals("expired", link.pair(pc.link()))
        assertEquals("network", link.pair(pc.link("http://127.0.0.1:1")))
        assertEquals("配對失敗不動原本的", pc.url, link.config.address)
    }

    @Test fun `she writes, it is stored, then acknowledged and alerted once`() = runBlocking<Unit> {
        paired()
        val seq = pc.add("剛剛看到一隻很胖的貓", kind = "proactive")
        eventually("通知") { alerts.isNotEmpty() }
        assertEquals(listOf("剛剛看到一隻很胖的貓"), texts())
        eventually("收到") { pc.acks.any { it["upto"] == seq } }
        assertEquals("沒打開畫面不算看過", 0L, pc.acks.last()["read"])
        link.setVisible(true)
        eventually("看過") { pc.acks.last()["read"] == seq }
        val next = pc.add("第二則")
        eventually("第二則也看過了") { pc.acks.last()["read"] == next }   // 要不要通知是在這之前決定的
        assertEquals(2, texts().size)
        assertEquals("正在看就不通知", 1, alerts.size)
    }

    @Test fun `my message goes out unchanged and shows once, above her answer`() = runBlocking<Unit> {
        paired()
        val text = "  <b>你好</b>\n\n👩‍👩‍👧‍👦 \"x\" "
        link.send(text)
        eventually("送到") { rows().singleOrNull()?.send == XlMessage.STORED }
        assertEquals(text, pc.said.single()["text"])
        pc.add("嗯？")
        eventually("回覆") { texts() == listOf(text, "嗯？") }
        assertEquals(1L, rows().first().seq)
    }

    @Test fun `lost answer and busy are resent with the same id, once on the computer`() = runBlocking<Unit> {
        paired()
        pc.loseAnswers = 1
        link.send("一")
        eventually("重送成功") { rows().first().send == XlMessage.STORED }
        pc.busy = 2
        link.send("二")
        eventually("忙完送到") { rows().all { it.send == XlMessage.STORED } }
        assertEquals(listOf("一", "二"), pc.said.map { it["text"] })
        assertEquals(listOf("一", "二"), texts())
    }

    @Test fun `thirty in a row arrive in order, none refused`() = runBlocking<Unit> {
        paired()
        repeat(30) { link.send("第 $it 則") }
        eventually("全部送到", 30) { pc.said.size == 30 && rows().all { it.send == XlMessage.STORED } }
        assertEquals((0 until 30).map { "第 $it 則" }, pc.said.map { it["text"] })
        assertEquals((0 until 30).map { "第 $it 則" }, texts())
    }

    @Test fun `long text is fine, over the limit fails and can be deleted`() = runBlocking<Unit> {
        paired()
        link.send("長".repeat(20_000))
        eventually("兩萬字送到") { rows().single().send == XlMessage.STORED }
        link.send("長".repeat(20_001))
        eventually("太長") { rows().last().send == XlMessage.FAILED }
        assertEquals("too_long", rows().last().why)
        link.send("後面的照送")
        eventually("後面的") { pc.said.last()["text"] == "後面的照送" }
        link.discard(rows().first { it.send == XlMessage.FAILED }.key)
        assertEquals(2, rows().size)
        assertTrue("只有送不出去的能刪", run { link.discard(rows().first().key); rows().size == 2 })
    }

    @Test fun `phone clock three hours off does not matter`() = runBlocking<Unit> {
        paired()
        val now = System.currentTimeMillis() / 1000
        pc.add("來自三小時後", at = now + 3 * 3600)
        pc.add("來自三小時前", at = now - 3 * 3600)
        eventually("兩則") { texts().size == 2 }
        assertEquals("照電腦的順序，不照時間", listOf("來自三小時後", "來自三小時前"), texts())
        link.send("可以送")
        eventually("送到") { pc.said.size == 1 }
    }

    @Test fun `away for a while, then everything comes, in order, no doubles`() = runBlocking<Unit> {
        paired()
        pc.add("一")
        eventually("一") { texts().size == 1 }
        pc.status = 502
        eventually("離線") { link.status == XlStatus.OFFLINE }
        repeat(120) { pc.add("補 $it") }
        link.send("離線時寫的")
        eventually("離線也留在畫面最下面") { texts().last() == "離線時寫的" }
        pc.status = 200
        link.retryNow()
        eventually("補齊", 30) { rows().size == 122 && rows().last().send == XlMessage.STORED }
        assertEquals(listOf("一") + (0 until 120).map { "補 $it" } + "離線時寫的", texts())
    }

    @Test fun `closed and opened again carries on without doubles`() = runBlocking<Unit> {
        paired()
        pc.add("一")
        eventually("一") { texts().size == 1 }
        val before = link.config.lastSeq
        open()
        assertEquals(before, link.config.lastSeq)
        // 存好了、位置還沒寫就被關掉：下次會再收一次同一則。
        link.config.lastSeq = 0
        pc.add("二")
        link.hold("screen", true)
        eventually("二") { texts().size == 2 }
        assertEquals(listOf("一", "二"), texts())
    }

    @Test fun `computer inbox rebuilt keeps old messages and takes the new ones`() = runBlocking<Unit> {
        paired()
        pc.add("舊的一", key = "a")
        pc.add("舊的二", key = "b")
        eventually("兩則") { texts().size == 2 }
        pc.box = "box-2"
        pc.items.clear()
        pc.add("舊的二", key = "b")
        pc.add("新的", key = "c")
        eventually("新的") { texts().contains("新的") }
        assertEquals(listOf("舊的一", "舊的二", "新的"), texts())
        eventually("新的 box 有 ack") { pc.acks.last()["box"] == "box-2" && pc.acks.last()["upto"] == 2L }
    }

    @Test fun `unpaired answer keeps the key and the conversation`() = runBlocking<Unit> {
        paired()
        pc.add("一")
        eventually("一") { texts().size == 1 }
        pc.status = 401
        eventually("沒配對") { link.status == XlStatus.REJECTED }
        assertTrue(link.paired)
        assertEquals(1, texts().size)
        pc.status = 200
        link.retryNow()
        eventually("恢復") { link.status == XlStatus.CONNECTED }
    }

    @Test fun `phone without any network says so at once`() = runBlocking<Unit> {
        paired()
        link.watchNetwork()
        val manager = context.getSystemService(ConnectivityManager::class.java)
        pc.hangs = 20_000
        suspend fun hanging() { val seen = pc.rounds; eventually("有一次收訊掛著") { pc.rounds > seen + 1 } }
        hanging()
        pc.status = 503
        hanging()
        assertEquals("掛著的那次還沒回來", XlStatus.CONNECTED, link.status)
        shadowOf(manager).networkCallbacks.forEach { it.onLost(manager.activeNetwork!!) }
        eventually("寫連不上", 4) { link.status == XlStatus.OFFLINE }
    }

    @Test fun `new address over the link is used, a forged one is not`() = runBlocking<Unit> {
        paired()
        val other = "https://new-words.trycloudflare.com"
        fun token(key: ByteArray, n: Long) =
            XlEnvelope.seal(key, pc.device, XlEnvelope.ADDRESS, "addr", "j", mapOf("url" to other, "n" to n))
        assertFalse(link.openAddress(token(pc.pairKey, 9)))
        assertFalse(link.openAddress("garbage"))
        assertEquals(pc.url, link.config.address)
        link.hold("screen", false)
        assertTrue(link.openAddress(token(pc.key, 9)))
        assertEquals(other, link.config.address)
        assertFalse("同一條再按一次", link.openAddress(token(pc.key, 9)))
    }

    @Test fun `new address from events is stored for next time`() = runBlocking<Unit> {
        paired()
        pc.addr = mapOf("url" to "https://next.trycloudflare.com", "n" to 7L)
        eventually("換網址") { link.config.address == "https://next.trycloudflare.com" }
        assertEquals(7L, link.config.addressN)
    }

    @Test fun `typing follows the computer`() = runBlocking<Unit> {
        paired()
        pc.typing = true
        eventually("在打字") { link.typing }
        pc.typing = false
        eventually("停了") { !link.typing }
    }

    @Test fun `approve works once and shows expired`() = runBlocking<Unit> {
        paired()
        fun action(token: String) = listOf(mapOf("type" to "approve", "label" to "✅ 照這樣做", "token" to token))
        pc.add("可以嗎？", key = "ok", actions = action("good"))
        pc.add("這個呢？", key = "late", actions = action("old"))
        eventually("兩則") { texts().size == 2 }
        assertNull(link.approve("ok"))
        assertNull(link.approve("ok"))
        assertEquals("expired", link.approve("late"))
        assertEquals(listOf(XlMessage.APPROVED, XlMessage.EXPIRED), rows().map { it.approval })
        assertEquals("✅ 照這樣做", rows().first().label)
        pc.status = 502
        assertEquals("network", link.approve("ok"))
    }

    @Test fun `an answer without a seq still shows as sent`() = runBlocking<Unit> {
        paired()
        pc.unkept = true
        link.send("不存的")
        eventually("送到") { rows().single().send == XlMessage.STORED }
        pc.add("回應")
        eventually("順序") { texts() == listOf("不存的", "回應") }
    }

    @Test fun `left the app with something unsent, the background job sends it`() = runBlocking<Unit> {
        paired()
        pc.status = 502
        link.send("還沒送")
        eventually("試過了") { link.status == XlStatus.OFFLINE }
        link.hold("screen", false)
        eventually("真的斷了") { !link.connecting }   // 還沒斷就換成 200，會被畫面那條先送掉
        var asked = false
        link.leave { asked = true }
        eventually("交代背景") { asked }
        pc.status = 200
        pc.add("剛好也有一則")
        link.once()
        assertEquals("還沒送", pc.said.single()["text"])
        assertEquals(listOf("剛好也有一則", "還沒送"), texts())
    }

    @Test fun `unpair keeps or clears the conversation as asked`() = runBlocking<Unit> {
        paired()
        pc.add("一")
        eventually("一") { texts().size == 1 }
        link.unpair(clear = false)
        assertEquals(XlStatus.UNPAIRED, link.status)
        assertNull(link.config.key)
        assertEquals(1, texts().size)
        val asked = pc.asked.size
        assertFalse("解除後不再連", link.connecting)
        assertTrue("頂多是剛好在路上的那一次", pc.asked.size <= asked + 1)
        assertNull(link.pair(pc.link()))
        link.unpair(clear = true)
        assertEquals(0, texts().size)
    }

    @Test fun `nothing readable leaves the phone`() = runBlocking<Unit> {
        paired()
        link.send("SECRET-WORDS")
        eventually("送到") { pc.said.size == 1 }
        assertTrue(pc.raw.none { "SECRET" in it })
        assertTrue(pc.raw.all { it.count { c -> c == '.' } == 4 })
    }

    @Test fun `buttons are read one by one, wherever approve stands`() = runBlocking<Unit> {
        paired()
        fun button(type: String, label: String) = mapOf("type" to type, "label" to label, "token" to "t-$label")
        pc.put(mapOf("key" to "a", "text" to "要嗎？", "actions" to listOf(button("future", "不認得"), 3, mapOf("label" to "沒有種類"),
            button("say", "好啊"), button("approve", "照這樣做"))))
        eventually("到了") { texts() == listOf("要嗎？") }
        val row = rows().single()
        assertEquals("照這樣做" to "t-照這樣做", row.label to row.token)
        @Suppress("UNCHECKED_CAST")
        assertEquals("看不懂的留著，畫面自己略過", listOf("future", "say"), (row.more()["actions"] as List<Json>).map { it["type"] })
    }

    @Test fun `events that change a message do not add one`() = runBlocking<Unit> {
        paired()
        pc.put(mapOf("key" to "a", "text" to "原本", "format" to "md", "quote" to mapOf("key" to "q", "role" to "me", "text" to "引用")))
        pc.put(mapOf("key" to "b", "text" to "收掉的"))
        pc.put(mapOf("key" to "c", "text" to "提醒", "card" to mapOf("title" to "提醒", "sections" to emptyList<Any>())))
        pc.put(mapOf("type" to "edit", "ref" to "a", "text" to "改過"))
        pc.put(mapOf("type" to "retract", "ref" to "b"))
        pc.put(mapOf("type" to "card_update", "ref" to "c", "card" to mapOf("title" to "新的", "sections" to emptyList<Any>())))
        pc.put(mapOf("type" to "edit", "ref" to "沒有這則", "text" to "x"))
        pc.put(mapOf("type" to "someday", "text" to "看不懂的種類"))
        pc.put(mapOf("text" to "", "actions" to listOf(mapOf("type" to "say", "label" to "空的"))))
        eventually("都收了") { link.config.lastSeq == 9L }
        assertEquals(listOf("改過", "提醒"), texts())
        assertEquals("沒帶的欄位照舊", "md", rows()[0].more()["format"])
        assertEquals("引用", (rows()[0].more()["quote"] as Map<*, *>)["text"])
        assertEquals("新的", (rows()[1].more()["card"] as Map<*, *>)["title"])
        assertEquals("略過不算擋下", emptyList<XlGuard>(), db.guards().all())
    }

    @Test fun `a link card goes under her words and changes nothing else`() = runBlocking<Unit> {
        paired()
        val say = mapOf("type" to "say", "label" to "好")
        pc.put(mapOf("key" to "a", "text" to "還有這個 https://a.example/ 你看", "kind" to "reply", "actions" to listOf(say)))
        pc.put(mapOf("type" to "card_update", "ref" to "a", "text" to "只有標題\na.example", "kind" to "notice", "actions" to emptyList<Any>(),
            "card" to mapOf("kind" to "link", "title" to "只有標題", "sections" to emptyList<Any>())))
        eventually("都收了") { link.config.lastSeq == 2L }
        val row = rows().single()
        assertEquals("還有這個 https://a.example/ 你看" to "reply", row.text to row.kind)
        assertEquals("好", (row.more()["actions"] as List<*>).filterIsInstance<Map<*, *>>().single()["label"])
        assertEquals("只有標題", (row.more()["card"] as Map<*, *>)["title"])
    }

    @Test fun `system notes and her posts stay out of the chat and do not ring`() = runBlocking<Unit> {
        paired()
        pc.put(mapOf("text" to "花費到 80%", "room" to "system"))
        pc.put(mapOf("text" to "今天看了貓", "room" to "daily"))
        eventually("收了，該通知的也通知了") { pc.acks.any { it["upto"] == 2L } }
        assertEquals(emptyList<String>(), texts())
        assertEquals(listOf("花費到 80%"), db.messages().newest(9, XlMessage.SYSTEM).map { it.text })
        assertEquals(listOf("今天看了貓"), db.messages().newest(9, XlMessage.DAILY).map { it.text })
        assertEquals(0, alerts.size)
        assertEquals("系統通知走自己的那一張", listOf("花費到 80%"), notes.last())
        link.see(XlMessage.SYSTEM, db.messages().newest(1, XlMessage.SYSTEM).single().key)
        pc.put(mapOf("text" to "備份好了", "room" to "system"))
        eventually("只放還沒看過的") { notes.last() == listOf("備份好了") }
    }

    @Test fun `quiet is kept on the phone and told to her, also after a while offline`() = runBlocking<Unit> {
        pc.about = pc.about + ("caps" to listOf("quiet"))
        pc.ops["facts"] = { mapOf("ok" to true) }
        paired()
        eventually("知道有哪些功能") { "quiet" in link.config.caps }
        pc.status = 503
        val until = System.currentTimeMillis() / 1000 + 3600
        link.quiet(until)
        assertTrue(link.config.quiet)
        pc.posts.clear()
        pc.status = 200
        link.retryNow()
        eventually("TA知道了") { told().isNotEmpty() }
        val item = (told().single().second["items"] as List<*>).single() as Map<*, *>
        assertEquals(listOf("quiet", until), listOf(item["kind"], (item["until"] as Number).toLong()))
        link.quiet(0)
        assertFalse(link.config.quiet)
        eventually("也說了可以吵了") { told().size == 2 }
    }

    @Test fun `always on is his choice for this phone and survives pairing again`() = runBlocking<Unit> {
        paired()
        link.config.alwaysOn = true
        link.quiet(System.currentTimeMillis() / 1000 + 3600)
        link.unpair(false)
        assertTrue(link.config.alwaysOn)
        assertFalse("別吵我跟著那台電腦走", link.config.quiet)
    }

    @Test fun `a reply from the notification goes out once and counts as read`() = runBlocking<Unit> {
        paired()
        pc.put(mapOf("text" to "一", "at" to 1_797_600_000L))
        pc.put(mapOf("text" to "二", "at" to 1_797_600_001L))
        eventually("通知") { link.config.lastSeq == 2L }
        assertEquals(emptyList<XlMessage>(), link.reply("  ", 2, 0))
        assertEquals("畫面拿到的是舊到新", listOf("一", "二"), link.page(9, XlMessage.CHAT).map { it.text })
        val lines = link.reply("好啊", upto = 2, since = 1_797_600_001L)
        assertEquals(listOf("二", "好啊"), lines.map { it.text })
        assertEquals(2L, link.config.read)
        eventually("送到") { rows().last().send == XlMessage.STORED }
        link.unpair(clear = false)
        assertEquals("沒配對不送", emptyList<XlMessage>(), link.reply("喂", 2, 0))
    }

    @Test fun `what she is doing and that he opened the app`() = runBlocking<Unit> {
        paired()
        pc.put(mapOf("type" to "presence", "text" to "在滑脆", "extra" to mapOf("state" to "working", "doing" to "滑脆")))
        eventually("TA在做的事") { link.config.her == "在滑脆" }
        assertEquals("不算一則訊息", emptyList<String>(), texts())
        link.config.see(XlMessage.SYSTEM, "a")
        link.config.see("chat", "b")
        assertEquals(mapOf(XlMessage.SYSTEM to "a"), link.config.seen)
        assertTrue("舊電腦不送", pc.posts.none { it.first.endsWith("facts") })
        pc.about = pc.about + ("caps" to listOf("facts"))
        pc.ops["facts"] = { mapOf("ok" to true) }
        fun told() = pc.posts.filter { it.first.endsWith("facts") }
        link.setVisible(true)
        eventually("說一次") { told().size == 1 }
        assertEquals("app_open", told().single().second.at("items").let { ((it as List<*>).single() as Map<*, *>)["kind"] })
        repeat(3) {   // 下一次問狀態，是在上一次要不要說都決定好以後
            val looks = pc.looks.size
            link.setVisible(false)
            link.setVisible(true)
            eventually("又問了一次狀態") { pc.looks.size > looks }
        }
        assertEquals("一直進出只算一次", 1, told().size)
    }

    @Test fun `the phone says what it can do and remembers what the computer can`() = runBlocking<Unit> {
        paired()
        eventually("問過狀態") { pc.looks.isNotEmpty() && link.config.about.isNotEmpty() }
        assertEquals("舊電腦沒有 caps", emptySet<String>(), link.config.caps)
        assertEquals(XlLink.CAN, pc.asked.last()["can"])
        pc.about = pc.about + ("caps" to listOf("action", "view_get"))
        link.setVisible(true)
        eventually("新的功能") { link.config.caps == setOf("action", "view_get") }
        assertEquals("重開還在", setOf("action", "view_get"), open().config.caps)
        link.unpair(clear = false)
        assertEquals(emptySet<String>(), link.config.caps)
    }

    private fun Json.at(vararg path: String): Any? = path.fold(this as Any?) { at, name -> (at as? Map<*, *>)?.get(name) }

    @Test fun `a button locks, keeps its id until it gets through, and shows what came of it`() = runBlocking<Unit> {
        paired()
        pc.put(mapOf("key" to "a", "text" to "提醒", "actions" to listOf(mapOf("type" to "command", "label" to "取消", "token" to "t1"),
            mapOf("type" to "say", "label" to "再說", "token" to "t2"), mapOf("type" to "input", "label" to "改", "token" to "t3"))))
        eventually("到了") { texts().size == 1 }
        suspend fun act(token: String) = rows().single().more().at("acts", token) as Json?
        val failed = link.act("a", "t1", null, null, once = false)
        assertEquals("failed" to "failed", failed["state"] to act("t1")!!["state"])
        assertTrue((failed["say"] as String).isNotEmpty())
        pc.ops["action"] = { mapOf("ok" to true, "say" to "收到") }
        val sent = link.act("a", "t1", failed["id"] as String, null, once = false)
        assertEquals("同一顆再按是同一個 id", failed["id"], sent["id"])
        assertEquals("等結果", "sent", act("t1")!!["state"])
        assertFalse("沒打字的不帶 value", pc.posts.last().second.containsKey("value"))
        assertFalse("一般按鈕不說解鎖過", pc.posts.last().second.containsKey("unlocked"))
        pc.put(mapOf("type" to "action_done", "ref" to "a", "text" to "取消好了", "extra" to mapOf("id" to sent["id"], "state" to "done"),
            "actions" to listOf(mapOf("type" to "say", "label" to "謝謝", "token" to "t9"))))
        eventually("做完") { act("t1")!!["state"] == "done" }
        assertEquals("取消好了", rows().single().more().at("result", "text"))
        assertEquals("說一句的，收到就算完", "done", link.act("a", "t2", null, null, once = true)["state"])
        link.act("a", "t3", null, "八點", once = false)
        assertEquals("八點", pc.posts.last().second["value"])
        assertEquals("選了什麼記著，畫面照它寫", "八點", act("t3")!!["value"])
        link.act("a", "t3", null, null, once = false, unlocked = true)
        assertEquals("要解鎖的那顆，解鎖過才送", true, pc.posts.last().second["unlocked"])
        for ((why, state) in listOf("used" to "done", "expired" to "expired", "unlock" to "failed", "busy" to "failed")) {
            pc.ops["action"] = { mapOf("ok" to false, "why" to why, "say" to "說明") }
            val answer = link.act("a", "t3", null, "x", once = false)
            assertEquals(state to "說明", answer["state"] to answer["say"])
        }
        pc.put(mapOf("type" to "edit", "ref" to "a", "text" to "新的提醒", "kind" to "notice", "actions" to
            listOf(mapOf("type" to "approve", "label" to "照這樣做", "token" to "good"))))
        eventually("換掉") { texts() == listOf("新的提醒") }
        assertNull(rows().single().more()["acts"])
        assertNull(rows().single().more()["result"])
        assertEquals("notice", rows().single().kind)
        assertNull(link.approve("a"))
        assertEquals("同意帶的是改過那一筆的號碼", 3L, (pc.approved.last()["seq"] as Number).toLong())
    }

    @Test fun `reactions from both sides, and mine is taken back when it did not arrive`() = runBlocking<Unit> {
        paired()
        pc.add("早安", key = "a")
        eventually("到了") { texts().size == 1 }
        suspend fun reacts() = rows().single().more()["reacts"]
        assertTrue("舊電腦沒有這個", link.react("a", "👍", true)!!.isNotEmpty())
        assertNull(reacts())
        pc.ops["react"] = { mapOf("ok" to true) }
        assertNull(link.react("a", "👍", true))
        assertNull(link.react("a", "👍", true))
        pc.put(mapOf("type" to "react", "ref" to "a", "extra" to mapOf("emoji" to "😂", "on" to true)))
        eventually("TA按的") { reacts() == mapOf("me" to listOf("👍"), "her" to listOf("😂")) }
        pc.put(mapOf("type" to "react", "ref" to "a", "extra" to mapOf("emoji" to "😂", "on" to false)))
        eventually("TA收回") { reacts() == mapOf("me" to listOf("👍")) }
        assertNull(link.react("a", "👍", false))
        assertNull(reacts())
    }

    @Test fun `quotes and deadlines go along, and a late one says so`() = runBlocking<Unit> {
        paired()
        pc.add("要買什麼", key = "a")
        eventually("到了") { texts().size == 1 }
        pc.status = 502
        link.send("牛奶", quote = "a")
        val key = rows().last().key
        eventually("試過一次") { link.status == XlStatus.OFFLINE }
        link.expire(key, 4_000_000_000)
        assertEquals("要買什麼", rows().last().more().at("quote", "text"))
        pc.status = 200
        link.retryNow()
        eventually("送到") { pc.said.size == 1 }
        assertEquals(mapOf("key" to "a"), pc.said.single()["quote"])
        assertEquals(4_000_000_000L, (pc.said.single()["expires_at"] as Number).toLong())
        eventually("存好") { rows().last().send == XlMessage.STORED }
        link.expire(key, null)
        assertNotNull("送到之後期限不能改", rows().last().more()["expires_at"])
        pc.late = true
        link.send("現在幫我開燈")
        eventually("過時") { rows().last().let { it.send == XlMessage.FAILED && it.why == "expired" } }
        pc.late = false
        link.send("那先不用")   // 照順序送：過時的那則要是還會再送，會排在它前面到
        eventually("下一則到了") { pc.said.any { it["text"] == "那先不用" } }
        assertEquals("過時的不再自動重送", listOf("牛奶", "那先不用"), pc.said.map { it["text"] })
        assertEquals(XlMessage.FAILED, rows().single { it.text == "現在幫我開燈" }.send)
    }

    @Test fun `past the deadline while the computer is away or busy, the phone says so itself`() = runBlocking<Unit> {
        paired()
        fun soon() = System.currentTimeMillis() / 1000 + 1
        for (away in listOf(true, false)) {
            if (away) pc.status = 502 else pc.busy = 1000
            link.send("開燈")
            val key = rows().last().key
            link.send("這則沒期限")
            val next = rows().last().key
            link.expire(key, soon())
            eventually("過時") { rows().first { it.key == key }.let { it.send == XlMessage.FAILED && it.why == "expired" } }
            assertEquals("沒期限的照樣等", XlMessage.WAITING, rows().first { it.key == next }.send)
            pc.status = 200
            pc.busy = 0
            link.retryNow()
            eventually("後面的送到") { rows().first { it.key == next }.send == XlMessage.STORED }
        }
        assertEquals(listOf("這則沒期限", "這則沒期限"), pc.said.map { it["text"] })
    }

    @Test fun `a line that did arrive before its deadline is not left as late`() = runBlocking<Unit> {
        paired()
        pc.loseAnswers = 1000
        link.send("其實收到了")
        val key = rows().last().key
        val due = System.currentTimeMillis() / 1000 + 1
        link.expire(key, due)
        eventually("電腦有收到，手機改回已送到") { rows().single().send == XlMessage.STORED }
        eventually("期限真的過了") { System.currentTimeMillis() > due * 1000 + 500 }
        assertEquals(XlMessage.STORED, rows().single().send)
    }

    @Test fun `an open card gets its changes, and what she is doing is kept`() = runBlocking<Unit> {
        paired()
        val seen = java.util.concurrent.CopyOnWriteArrayList<Json>()
        link.listeners.add(object : XlLink.Listener {
            override fun messagesChanged() = Unit
            override fun stateChanged() = Unit
            override fun viewChanged(value: Json) { seen.add(value) }
        })
        assertEquals(false, link.view("console")["ok"])
        pc.ops["view_get"] = { mapOf("ok" to true, "key" to "view:${it["name"]}", "card" to mapOf("title" to "控制台")) }
        assertEquals("view:console", link.view("console")["key"])
        pc.put(mapOf("type" to "card_update", "ref" to "view:console", "card" to mapOf("title" to "新的")))
        pc.put(mapOf("type" to "presence", "text" to "TA正在滑脆", "extra" to mapOf("state" to "working", "doing" to "滑脆")))
        eventually("狀態") { link.config.about.at("her", "say") == "TA正在滑脆" }
        assertEquals("新的", seen.single().at("card", "title"))
        assertEquals(emptyList<String>(), texts())
    }

    @Test fun `pages ask only what pages may ask`() = runBlocking<Unit> {
        paired()
        pc.ops["search"] = { mapOf("ok" to true, "items" to listOf(mapOf("key" to "past:1", "text" to it["q"]))) }
        assertEquals("找這個", (link.call("search", mapOf("q" to "找這個")).at("items") as List<*>).map { (it as Map<*, *>)["text"] }.single())
        for (path in listOf("messages", "approve", "action", "pair", "events", "../status")) {
            try {
                link.call(path, emptyMap())
                throw AssertionError("不該放行：$path")
            } catch (_: IllegalArgumentException) { }
        }
        assertEquals(listOf("search"), pc.posts.map { it.first })
        pc.status = 502
        assertEquals("network", link.call("history", emptyMap())["why"])
    }

    @Test fun `a settings page is kept and used when it did not change or the computer is away`() = runBlocking<Unit> {
        paired()
        var version = "a"
        pc.ops["panel_page"] = { mapOf("ok" to true, "version" to version) +
            if (it["have"] == version) emptyMap() else mapOf("html" to "<p>$version</p>") }
        suspend fun page() = link.call("panel_page", mapOf("name" to "panel"))["html"]
        assertEquals("<p>a</p>", page())
        assertEquals("<p>a</p>", page())
        assertEquals(listOf("", "a"), pc.posts.map { it.second["have"] })
        version = "b"
        assertEquals("<p>b</p>", page())
        pc.status = 502
        assertEquals("<p>b</p>", page())
        assertEquals("日記沒存過，連不上就是連不上", false, link.call("panel_page", mapOf("name" to "diary"))["ok"])
    }

    /** 電腦手上的一個檔：[at] 塊收到什麼由 [answer] 決定，null 是照給。 */
    private fun serve(bytes: ByteArray, asked: MutableList<Int> = mutableListOf(), answer: (Int) -> Json? = { null }): String {
        pc.ops["blob_get"] = {
            val part = (it["part"] as Number).toInt().also { n -> synchronized(asked) { asked.add(n) } }
            val at = part * XlFiles.PART.toInt()
            answer(part) ?: mapOf("ok" to true, "part" to part, "size" to bytes.size,
                "data" to java.util.Base64.getEncoder().encodeToString(bytes.copyOfRange(at, minOf(bytes.size, at + XlFiles.PART.toInt()))))
        }
        return java.security.MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
    }

    private fun told() = pc.posts.filter { it.first == "facts" || it.first == "touch" }

    @Test fun `what he does with her is kept while the computer is away and sent once, with the same id`() = runBlocking<Unit> {
        pc.about = pc.about + ("caps" to listOf("touch", "play", "acts"))
        pc.ops["facts"] = { mapOf("ok" to true) }
        pc.ops["touch"] = { mapOf("ok" to true, "say" to "") }
        paired()
        eventually("知道有哪些功能") { "acts" in link.config.caps }
        pc.status = 503
        link.did("room", "暮紫漸層", 1, 1_798_142_460)
        val pat = mapOf("id" to "t-1", "part" to "body", "kind" to "play", "n" to 2, "at" to 1_798_142_470L)
        assertEquals("network", link.touch(pat)["why"])
        val ids = db.deeds().run { listOf(first()!!.id) }
        // 關掉 App 再打開：還在，連上就送，id 沒換。
        open()
        assertEquals(ids.single(), db.deeds().first()!!.id)
        pc.posts.clear()
        pc.status = 200
        link.hold("screen", true)
        eventually("都送到") { db.deeds().first() == null }
        assertEquals(listOf("facts", "touch"), told().map { it.first })
        assertEquals(listOf(ids.single(), "t-1"), told().map { it.second["id"] })
        val act = (told().first().second["items"] as List<*>).single() as Map<*, *>
        assertEquals(listOf("act", "room", "暮紫漸層"), listOf(act["kind"], act["what"], act["name"]))
    }

    @Test fun `an old computer gets none of it, and one it refuses is dropped`() = runBlocking<Unit> {
        paired()
        link.did("voice")
        assertEquals("unsupported", link.touch(mapOf("id" to "t-2", "part" to "body", "kind" to "orb", "n" to 1))["why"])
        assertNull(db.deeds().first())
        assertEquals(emptyList<Any>(), told())
        // 說會、卻沒有這支介面（404）：不要一直擋在最前面。
        pc.about = pc.about + ("caps" to listOf("acts"))
        link.lookAgain()
        eventually("知道有哪些功能") { "acts" in link.config.caps }
        link.did("voice")
        eventually("丟掉") { told().isNotEmpty() && db.deeds().first() == null }
    }

    @Test fun `unpairing forgets what was not sent`() = runBlocking<Unit> {
        pc.about = pc.about + ("caps" to listOf("acts"))
        paired()
        eventually("知道有哪些功能") { "acts" in link.config.caps }
        pc.status = 503
        link.did("diary")
        assertNotNull(db.deeds().first())
        link.unpair(false)
        assertNull(db.deeds().first())
    }

    @Test fun `a file comes whole or not at all`() = runBlocking<Unit> {
        paired()
        val bytes = ByteArray(XlFiles.PART.toInt() * 2 + 700) { it.toByte() }
        val hash = serve(bytes)
        val got = link.files.get("f_1", hash, bytes.size.toLong())
        assertTrue(bytes.contentEquals(java.io.File(got["path"] as String).readBytes()))
        val other = link.files.get("f_1", "0".repeat(64), bytes.size.toLong())
        assertEquals("雜湊不對", "broken", other["why"])
        assertNull(link.files.kept("0".repeat(64)))
        assertEquals(mapOf(hash to got["path"]), link.files.keptIn("""{"files":[{"sha256":"$hash"},{"sha256":"${"1".repeat(64)}"}]}"""))
    }

    @Test fun `a cut download goes on from the part it stopped at`() = runBlocking<Unit> {
        paired()
        val bytes = ByteArray(XlFiles.PART.toInt() * 3) { (it / 7).toByte() }
        var cut = true
        val asked = mutableListOf<Int>()
        val hash = serve(bytes, asked) { part -> if (cut && part == 2) mapOf("ok" to false, "why" to "network", "say" to "連不上電腦。") else null }
        val first = link.files.get("f_1", hash, bytes.size.toLong())
        assertEquals("network", first["why"])
        assertEquals(listOf(0, 1, 2, 2, 2, 2), asked)
        cut = false
        asked.clear()
        // 換一個行程（App 被關掉重開）也一樣接得上。
        val again = open().files.get("f_1", hash, bytes.size.toLong())
        assertEquals(true, again["ok"])
        assertEquals(listOf(2), asked)
    }

    @Test fun `the same picture wanted twice is fetched once, and a gone one says so`() = runBlocking<Unit> {
        paired()
        val asked = mutableListOf<Int>()
        val hash = serve(ByteArray(900) { 5 }, asked)
        val both = listOf(async { link.files.get("f_1", hash, 900) }, async { link.files.get("f_1", hash, 900) }).map { it.await() }
        assertEquals(both[0]["path"], both[1]["path"])
        assertEquals(true, link.files.get("f_1", hash, 900)["ok"])
        assertEquals(listOf(0), asked)
        serve(ByteArray(1)) { mapOf("ok" to false, "why" to "not_found", "say" to "沒有這個檔") }
        assertEquals("檔案過期了", link.files.get("f_2", "2".repeat(64), 1)["say"])
        assertEquals("手機有存的照樣看", true, link.files.get("f_1", hash, 900)["ok"])
    }

    @Test fun `files nobody mentions are swept after a week, the rest stay`() = runBlocking<Unit> {
        paired()
        val old = System.currentTimeMillis() - 8 * 24 * 3600 * 1000L
        val kept = link.files.get("f_1", serve(ByteArray(10) { 1 }), 10)["path"] as String
        val loose = link.files.get("f_2", serve(ByteArray(10) { 2 }), 10)["path"] as String
        val fresh = link.files.get("f_3", serve(ByteArray(10) { 3 }), 10)["path"] as String
        listOf(kept, loose).forEach { java.io.File(it).setLastModified(old) }
        link.files.sweep { it == java.io.File(kept).name }
        assertEquals(listOf(true, false, true), listOf(kept, loose, fresh).map { java.io.File(it).exists() })
    }

    @Test fun `a message of only files says what it is`() {
        fun gist(text: String, extra: String) = XlMessage(key = "a", gen = 0, pos = 0, role = "her", kind = "reply", text = text, at = 0, extra = extra).gist()
        assertEquals("[圖片] [檔案] 報告.pdf", gist("", """{"files":[{"kind":"chart"},{"kind":"file","name":"報告.pdf"}]}"""))
        assertEquals("給你", gist("給你", """{"files":[{"kind":"image"}]}"""))
        assertEquals("[地圖] 台北車站", gist("", """{"map":{"q":"台北車站","label":"台北車站"}}"""))
    }
}
