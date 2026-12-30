package app.buddy.phone

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import androidx.room.Room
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
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** 手機端擋下的四種：記次數、送一次、電腦收到才扣，而且不影響收訊息。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class GuardTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val pc = FakePc()
    private var db = file()
    private val scopes = mutableListOf<CoroutineScope>()
    private lateinit var link: XlLink

    /** 真的檔案，關掉再開才測得到有沒有留下來。 */
    private fun file() = XlDatabase.open(context)

    private fun open(): XlLink {
        scopes.forEach { it.cancel() }
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO).also { scopes.add(it) }
        return XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(), notify = { _, _ -> },
            scope = scope, retrySeconds = listOf(1)).also { link = it }
    }

    private suspend fun connect() {
        link.hold("screen", true)
        eventually("連上") { link.status == XlStatus.CONNECTED }
    }

    private suspend fun disconnect() {
        link.hold("screen", false)
        eventually("真的斷了") { !link.connecting }
    }

    private suspend fun waiting() = db.guards().all().filter { it.batch == "" }.associate { it.kind to it.count }
    private suspend fun texts() = db.messages().newest(500).reversed().map { it.text }
    private fun counts(vararg some: Pair<String, Int>) = XlGuard.KINDS.associateWith { 0 } + some

    @Suppress("UNCHECKED_CAST")
    private fun Json.counts() = (this["counts"] as Json).mapValues { (it.value as Number).toInt() }

    @Before fun start() = runBlocking<Unit> {
        pc.server.start()
        open()
        assertNull(link.pair(pc.link()))
        eventually("配對好了，還沒有連") { link.paired && !link.connecting }
    }

    @After fun stop() {
        scopes.forEach { it.cancel() }
        pc.server.close()
        db.close()
    }

    @Test fun `normal use counts nothing and sends no guard field`() = runBlocking<Unit> {
        pc.knowsGuard = true
        connect()
        val good = XlEnvelope.seal(pc.key, pc.device, XlEnvelope.ADDRESS, "addr", "j",
            mapOf("url" to "https://new-words.trycloudflare.com", "n" to 9L))
        // 看起來怪但是正常的：空的（不成泡泡）、沒見過的種類、沒見過的欄位、只有表情、三小時後的時間。
        pc.put(mapOf("type" to "from_the_future", "text" to "看不懂"))
        pc.items.add(mapOf("seq" to 2L, "key" to "k2", "role" to "her", "kind" to "someday", "text" to "🐳", "new" to 1,
            "at" to System.currentTimeMillis() / 1000 + 3 * 3600))
        pc.items.add(mapOf("seq" to 3L, "key" to "k3"))
        eventually("三則都收到，只有一則要顯示") { link.config.lastSeq == 3L }
        assertEquals(listOf("🐳"), texts())
        // 連不上、伺服器壞掉、沒配對是連線的事，不算擋下。
        for (status in listOf(502, 404, 401)) { pc.status = status; val seen = pc.refused; link.retryNow()
            eventually("真的碰到一次 $status") { pc.refused > seen } }
        pc.status = 200
        link.retryNow()
        eventually("恢復") { link.status == XlStatus.CONNECTED }
        disconnect()
        assertTrue(link.openAddress(good))
        assertFalse("同一個連結再按一次：不用換，也不算擋下", link.openAddress(good))
        assertEquals(emptyList<XlGuard>(), db.guards().all())
        assertTrue(pc.asked.none { "guard" in it })
    }

    @Test fun `each kind is counted, sent once in the agreed shape, then cleared`() = runBlocking<Unit> {
        pc.knowsGuard = true
        val before = System.currentTimeMillis() / 1000
        assertEquals("link", link.pair("https://example.com/SECRET"))
        assertEquals("address", link.pair("buddy://pair?v=1&k=${"A".repeat(43)}&s=x&n=n&a=http://SECRET"))
        link.notPairLink()
        assertFalse(link.openAddress("SECRET"))
        assertFalse(link.openAddress(""))
        assertEquals(mapOf(XlGuard.PAIR_LINK to 3, XlGuard.ADDRESS_LINK to 2), waiting())
        pc.garbage = 1
        // 兩則格式不對的，夾在兩則正常的中間：正常的照收，位置照走。
        pc.add("前")
        pc.items.add(mapOf("seq" to 2L, "text" to "SECRET 沒有 key"))
        pc.items.add(mapOf("seq" to 3L, "key" to 3, "text" to "SECRET key 不是字"))
        pc.add("後")
        connect()
        eventually("都送到") { pc.guards.sumOf { it.counts().values.sum() } == 8 && db.guards().all().isEmpty() }
        assertEquals(listOf("前", "後"), texts())
        assertEquals(4L, link.config.lastSeq)
        val total = XlGuard.KINDS.associateWith { kind -> pc.guards.sumOf { it.counts()[kind]!! } }
        assertEquals(counts(XlGuard.PAIR_LINK to 3, XlGuard.ADDRESS_LINK to 2, XlGuard.RESPONSE to 1, XlGuard.ITEM to 2), total)
        for (guard in pc.guards) {
            assertEquals(setOf("id", "counts", "last_at"), guard.keys)
            assertEquals(XlGuard.KINDS.toSet(), guard.counts().keys)
            assertEquals(guard["id"], java.util.UUID.fromString(guard["id"] as String).toString())
            assertTrue((guard["last_at"] as Number).toLong() in before..before + 60)
            assertFalse("SECRET" in guard.toString())
        }
        val asked = pc.asked.size
        pc.add("再一則")
        eventually("再一則") { texts().size == 3 }
        eventually("又問了") { pc.asked.size > asked + 1 }
        assertFalse("清掉就不再帶", "guard" in pc.asked.last())
    }

    @Test fun `an address link older than the one in use is counted`() = runBlocking<Unit> {
        fun link(url: String, n: Long) = XlEnvelope.seal(pc.key, pc.device, XlEnvelope.ADDRESS, "addr", "j",
            mapOf("url" to url, "n" to n))
        assertTrue(link.openAddress(link("https://b.example", 9)))
        assertFalse(link.openAddress(link("https://a.example", 8)))
        assertFalse("同一個編號、別的網址", link.openAddress(link("https://c.example", 9)))
        assertFalse(link.openAddress(link("http://d.example", 10)))
        assertEquals("https://b.example" to 9L, link.config.address to link.config.addressN)
        assertEquals(mapOf(XlGuard.ADDRESS_LINK to 3), waiting())
    }

    @Test fun `an item that is not an object is counted too`() = runBlocking<Unit> {
        link.notPairLink()
        pc.eventsAnswer = mapOf("box" to pc.box, "items" to listOf("文字", null, mapOf("key" to "k", "seq" to "三")), "more" to false, "last_seq" to 0,
            "typing" to false, "addr" to null)
        connect()
        eventually("三個都記") { waiting() == mapOf(XlGuard.ITEM to 3) }
    }

    @Test fun `an opened answer without its required fields is a bad response`() = runBlocking<Unit> {
        pc.eventsAnswer = mapOf("items" to emptyList<Any>())
        connect()
        eventually("記一筆") { db.guards().all().sumOf { it.count } == 1 }
        assertEquals(XlGuard.RESPONSE, db.guards().all().single().kind)
    }

    @Test fun `lost answer resends the same batch with the same id, new ones wait for the next`() = runBlocking<Unit> {
        pc.knowsGuard = true
        pc.loseGuardAnswers = 2
        link.notPairLink()
        link.hold("screen", true)
        eventually("第一次送了") { pc.guards.size == 1 }
        link.openAddress("garbage")
        link.notPairLink()
        eventually("兩批都到", 30) { pc.guards.size == 2 && db.guards().all().isEmpty() }
        assertEquals(counts(XlGuard.PAIR_LINK to 1), pc.guards[0].counts())
        assertEquals(counts(XlGuard.PAIR_LINK to 1, XlGuard.ADDRESS_LINK to 1), pc.guards[1].counts())
        val sent = pc.asked.mapNotNull { it["guard"] as? Map<*, *> }
        assertEquals("兩次不見加一次成功，內容一樣", listOf(pc.guards[0], pc.guards[0], pc.guards[0], pc.guards[1]), sent)
    }

    @Test fun `someone else's guard_ok does not clear anything`() = runBlocking<Unit> {
        link.notPairLink()
        pc.eventsAnswer = mapOf("box" to pc.box, "items" to emptyList<Any>(), "more" to false, "last_seq" to 0,
            "typing" to false, "addr" to null, "guard_ok" to "11111111-1111-4111-8111-111111111111")
        connect()
        assertEquals(1, db.guards().all().single().count)
    }

    @Test fun `closed and opened again keeps the counts and the batch id`() = runBlocking<Unit> {
        link.notPairLink()
        connect()
        eventually("舊電腦收到了") { pc.asked.any { "guard" in it } }
        disconnect()
        link.notPairLink()
        val id = db.guards().all().first { it.batch != "" }.batch
        db.close()
        db = file()
        open()
        assertEquals(setOf(id, ""), db.guards().all().map { it.batch }.toSet())
        pc.knowsGuard = true
        connect()
        eventually("兩批都到") { pc.guards.size == 2 && db.guards().all().isEmpty() }
        assertEquals(id, pc.guards[0]["id"])
    }

    @Test fun `an old computer that ignores guard still sends and receives`() = runBlocking<Unit> {
        repeat(3) { link.notPairLink() }
        connect()
        pc.add("一")
        link.send("二")
        eventually("收發照常") { texts() == listOf("一", "二") && pc.said.size == 1 }
        eventually("ack 照常") { link.config.ackedUpto == 2L }
        assertEquals(3, db.guards().all().single().count)
        assertEquals("一直是同一批", 1, pc.asked.mapNotNull { (it["guard"] as? Map<*, *>)?.get("id") }.toSet().size)
    }

    @Test fun `a broken guard table does not stop messages`() = runBlocking<Unit> {
        db.openHelper.writableDatabase.execSQL("DROP TABLE guard")
        assertEquals("link", link.pair("nonsense"))
        pc.items.add(mapOf("seq" to 1L))
        pc.add("照收")
        connect()
        eventually("照收") { texts() == listOf("照收") }
        link.send("照送")
        eventually("照送") { pc.said.size == 1 }
    }

    @Test fun `counts stop at one hundred thousand`() = runBlocking<Unit> {
        db.guards().note(XlGuard.ITEM, 99_999, 1)
        db.guards().note(XlGuard.ITEM, 5, 2)
        db.guards().note(XlGuard.RESPONSE, 200_000, 3)
        assertEquals(mapOf(XlGuard.ITEM to 100_000, XlGuard.RESPONSE to 100_000), waiting())
    }

    @Test fun `the first version's database opens with its messages kept`() = runBlocking<Unit> {
        db.close()
        val name = "buddy.db"
        context.deleteDatabase(name)
        // 0.1.0（資料庫第 1 版）建的表，照當時 Room 產生的語句。
        SQLiteDatabase.openOrCreateDatabase(context.getDatabasePath(name).also { it.parentFile!!.mkdirs() }, null).use { old ->
            old.execSQL("CREATE TABLE IF NOT EXISTS `message` (`id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, " +
                "`key` TEXT NOT NULL, `gen` INTEGER NOT NULL, `pos` INTEGER NOT NULL, `seq` INTEGER, `role` TEXT NOT NULL, " +
                "`kind` TEXT NOT NULL, `text` TEXT NOT NULL, `at` INTEGER NOT NULL, `send` INTEGER NOT NULL, `why` TEXT, " +
                "`label` TEXT, `token` TEXT, `approval` INTEGER NOT NULL)")
            old.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS `index_message_key` ON `message` (`key`)")
            old.execSQL("CREATE INDEX IF NOT EXISTS `index_message_gen_pos_id` ON `message` (`gen`, `pos`, `id`)")
            old.execSQL("INSERT INTO message (`key`,gen,pos,role,kind,text,at,send,approval) VALUES ('k1',1,1,'her','reply','舊的',1,0,0)")
            old.version = 1
        }
        db = file()
        assertEquals(listOf("舊的"), texts())
        db.guards().note(XlGuard.ITEM, 1, 1)
        assertEquals(1, db.guards().all().size)
    }

    @Test fun `0_1_2's database upgrades with every message, button and unsent line kept`() = runBlocking<Unit> {
        db.close()
        context.deleteDatabase("buddy.db")
        SQLiteDatabase.openOrCreateDatabase(context.getDatabasePath("buddy.db").also { it.parentFile!!.mkdirs() }, null).use { old ->
            old.execSQL("CREATE TABLE IF NOT EXISTS `message` (`id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, " +
                "`key` TEXT NOT NULL, `gen` INTEGER NOT NULL, `pos` INTEGER NOT NULL, `seq` INTEGER, `role` TEXT NOT NULL, " +
                "`kind` TEXT NOT NULL, `text` TEXT NOT NULL, `at` INTEGER NOT NULL, `send` INTEGER NOT NULL, `why` TEXT, " +
                "`label` TEXT, `token` TEXT, `approval` INTEGER NOT NULL)")
            old.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS `index_message_key` ON `message` (`key`)")
            old.execSQL("CREATE INDEX IF NOT EXISTS `index_message_gen_pos_id` ON `message` (`gen`, `pos`, `id`)")
            old.execSQL("CREATE TABLE IF NOT EXISTS `guard` (`batch` TEXT NOT NULL, `kind` TEXT NOT NULL, " +
                "`count` INTEGER NOT NULL, `at` INTEGER NOT NULL, PRIMARY KEY(`batch`, `kind`))")
            repeat(500) { n ->
                old.execSQL("INSERT INTO message (`key`,gen,pos,seq,role,kind,text,at,send,label,token,approval) VALUES " +
                    "(?,1,?,?,'her','reply',?,1,0,?,?,?)", arrayOf<Any?>("k$n", n, n, "第 $n 則", "照這樣做".takeIf { n == 7 }, "good".takeIf { n == 7 }, if (n == 7) 1 else 0))
            }
            old.execSQL("INSERT INTO message (`key`,gen,pos,role,kind,text,at,send,approval) VALUES ('self:x',?,0,'me','self','還沒送的',1,1,0)",
                arrayOf<Any?>(XlMessage.PENDING))
            old.execSQL("INSERT INTO guard VALUES ('', 'bad_item', 3, 1)")
            old.version = 2
        }
        db = file()
        assertEquals((0 until 500).map { "第 $it 則" } + "還沒送的", db.messages().newest(1000).reversed().map { it.text })
        val button = db.messages().find("k7")!!
        assertEquals(listOf("照這樣做", "good", 1, "message", "chat", "{}"),
            listOf(button.label, button.token, button.approval, button.type, button.room, button.extra))
        assertEquals(3, db.guards().all().single().count)
        open()
        connect()
        eventually("升級前沒送的照樣送") { pc.said.any { it["text"] == "還沒送的" } }
    }
}
