package app.buddy.phone

import android.Manifest
import android.app.Notification
import android.app.usage.UsageEvents.Event.ACTIVITY_PAUSED
import android.app.usage.UsageEvents.Event.ACTIVITY_RESUMED
import android.app.usage.UsageEvents.Event.SCREEN_NON_INTERACTIVE
import android.content.Context
import androidx.core.app.NotificationCompat
import androidx.room.Room
import com.nimbusds.jose.util.JSONObjectUtils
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
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.File
import java.time.ZoneId

/** 手機上的事給TA知道：遮驗證碼、哪些通知算、用了哪個 App、TA想看時的回答。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class PhoneTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val pc = FakePc()
    private val db = Room.inMemoryDatabaseBuilder(context, XlDatabase::class.java).build()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var link: XlLink

    @Before fun start() {
        pc.server.start()
        link = XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(), notify = { _, _ -> },
            scope = scope, retrySeconds = listOf(1, 1, 60))
    }

    @After fun stop() {
        pc.hangs = 0
        scope.cancel()
        pc.server.close()
        db.close()
    }

    private fun paired() = runBlocking {
        pc.about = pc.about + ("caps" to listOf("phone", "facts"))
        pc.ops["facts"] = { mapOf("ok" to true) }
        assertNull(link.pair(pc.link()))
        link.hold("screen", true)
        eventually("知道有哪些功能") { "phone" in link.config.caps }
    }

    // ---- 驗證碼 ----

    @Suppress("UNCHECKED_CAST")
    @Test fun `codes are hidden and everything that only looks like one goes through, same as the computer`() {
        val vectors = JSONObjectUtils.parse(File("../../test/notice_vectors.json").readText())
        val mask = vectors["mask"] as List<Json>
        val keep = vectors["keep"] as List<Json>
        assertTrue(mask.size >= 3 && keep.size >= 4)
        for (one in mask) {
            val clean = XlNoticeCode.mask(one["title"] as String, one["text"] as String)
            val out = clean.title + "\n" + clean.text
            assertTrue("$one", clean.count > 0 && XlNoticeCode.MASKED in out)
            for (gone in one["gone"] as List<String>) assertFalse("$one", gone in out)
            for (kept in one["kept"] as List<String>) assertTrue("$one", kept in out)
        }
        for (one in keep) XlNoticeCode.mask(one["title"] as String, one["text"] as String).let {
            assertEquals("$one", listOf(one["title"], one["text"], 0), listOf(it.title, it.text, it.count))
        }
    }

    // ---- 哪些通知算 ----

    private fun note(change: NotificationCompat.Builder.() -> Unit): Notification =
        NotificationCompat.Builder(context, "x").setSmallIcon(android.R.drawable.ic_menu_help).apply(change).build()

    @Test fun `people and shops count, players and downloads do not`() {
        assertEquals("小明" to "晚上吃火鍋嗎", XlNotices.notice(note { setContentTitle("小明"); setContentText("晚上吃火鍋嗎") }))
        assertEquals("長的那份" to "整段都在這裡", XlNotices.notice(note {
            setContentTitle("長的那份"); setContentText("整段…"); setStyle(NotificationCompat.BigTextStyle().bigText("整段都在這裡")) }))
        assertEquals("來電也算" to "媽媽", XlNotices.notice(note {
            setContentTitle("來電也算"); setContentText("媽媽"); setCategory(Notification.CATEGORY_CALL); setOngoing(true) }))
        val me = androidx.core.app.Person.Builder().setName("我").build()
        val him = androidx.core.app.Person.Builder().setName("阿哲").build()
        assertEquals("火鍋群" to "阿哲：我到了", XlNotices.notice(note {
            setStyle(NotificationCompat.MessagingStyle(me).setConversationTitle("火鍋群").setGroupConversation(true).addMessage("我到了", 1L, him)) }))
        for ((name, some) in listOf<Pair<String, NotificationCompat.Builder.() -> Unit>>(
            "播放中" to { setCategory(Notification.CATEGORY_TRANSPORT) }, "導航" to { setCategory(Notification.CATEGORY_NAVIGATION) },
            "下載" to { setProgress(100, 5, false) }, "常駐" to { setOngoing(true) }))
            assertNull(name, XlNotices.notice(note { setContentTitle("標題"); setContentText("內文"); some() }))
        assertNull("沒有字", XlNotices.notice(note { }))
    }

    @Test fun `notices are kept first, sent once, and counted without their content`() = runBlocking<Unit> {
        pc.knowsGuard = true
        paired()
        val item = mapOf("kind" to "notice", "id" to "n1", "at" to 1_798_142_460L, "pkg" to "fake.line", "app" to "LINE", "title" to "小明", "text" to "在嗎")
        link.notices(listOf(item), 1)
        eventually("送到") { pc.posts.any { it.first == "facts" && "$it".contains("n1") } && db.deeds().first() == null }
        pc.add("有新訊息就會帶紀錄")
        eventually("記一筆") { pc.guards.isNotEmpty() }
        assertEquals(1, ((pc.guards.first()["counts"] as Json)["notice_code"] as Number).toInt())
        assertFalse("${pc.guards}".contains("小明"))
        link.config.phonePaused = true
        link.notices(listOf(item + ("id" to "n2")), 0)
        assertNull(db.deeds().first())
        assertTrue("停著，或挑掉的", link.phone.skips("fake.line"))
        link.config.phonePaused = false
        link.config.phoneSkip = setOf("fake.bank")
        assertTrue(link.phone.skips("fake.bank") && link.phone.skips(context.packageName) && !link.phone.skips("fake.line"))
    }

    // ---- 用了哪個 App ----

    @Test fun `only apps he opens himself count, and Settings is one of them`() {
        val packages = shadowOf(context.packageManager)
        fun installed(pkg: String, vararg kinds: String) = kinds.forEach { kind ->
            val name = android.content.ComponentName(pkg, "$pkg.$kind")
            packages.addActivityIfNotPresent(name)
            packages.addIntentFilterForActivity(name, android.content.IntentFilter(android.content.Intent.ACTION_MAIN).apply {
                addCategory("android.intent.category.$kind")
                addCategory(android.content.Intent.CATEGORY_DEFAULT)
                priority = if (pkg == "fake.home") 1 else 0
            })
        }
        installed("fake.home", "HOME"); installed("fake.settings", "LAUNCHER", "HOME"); installed("fake.video", "LAUNCHER"); installed("fake.permission", "OTHER")
        shadowOf(context.getSystemService(android.app.AppOpsManager::class.java)).setMode(
            android.app.AppOpsManager.OPSTR_GET_USAGE_STATS, android.os.Process.myUid(), context.packageName, android.app.AppOpsManager.MODE_ALLOWED)
        val now = System.currentTimeMillis()
        val usage = shadowOf(context.getSystemService(android.app.usage.UsageStatsManager::class.java))
        listOf("fake.home", "fake.settings", "fake.video", "fake.permission").forEachIndexed { i, pkg ->
            usage.addEvent(pkg, now - 200_000 + i * 40_000, ACTIVITY_RESUMED)
            usage.addEvent(pkg, now - 170_000 + i * 40_000, ACTIVITY_PAUSED)
        }
        assertEquals(listOf("fake.settings", "fake.video"), link.phone.used(now).map { it["pkg"] })
    }

    private fun on(pkg: String, at: Int) = XlUsage.Event(pkg, ACTIVITY_RESUMED, at * 1000L)
    private fun off(pkg: String, at: Int) = XlUsage.Event(pkg, ACTIVITY_PAUSED, at * 1000L)
    private fun List<XlUsage.Session>.text() = map { "${it.pkg} ${it.start / 1000}-${it.until / 1000}" }

    @Test fun `app sessions end when he leaves or the screen goes off, and an open one is told now and then`() {
        val first = XlUsage.step(XlUsage.State(0), listOf(
            on("threads", 0), off("threads", 100), on("threads", 101),      // 換一頁，還是同一次
            off("threads", 300), on("bank", 301), off("bank", 304),          // 三秒，不算
            on("line", 305), off("line", 400), XlUsage.Event("android", SCREEN_NON_INTERACTIVE, 401_000)), 500_000)
        assertEquals(listOf("threads 0-300", "line 305-400"), first.done.text())
        val open = XlUsage.step(XlUsage.State.of(first.state.text()), listOf(on("map", 600)), 700_000)
        assertEquals(listOf("map 600-700"), open.done.text())
        val soon = XlUsage.step(open.state, emptyList(), 800_000)
        assertEquals("剛說過", emptyList<String>(), soon.done.text())
        val later = XlUsage.step(soon.state, emptyList(), 1_001_000)
        assertEquals("同一個開始時間，電腦會往後接", listOf("map 600-1001"), later.done.text())
        val end = XlUsage.step(later.state, listOf(off("map", 1_100)), 1_200_000)
        assertEquals(listOf("map 600-1100"), end.done.text())
        assertEquals(1_200_000L, XlUsage.State.of(end.state.text()).upto)
        assertEquals(0L, XlUsage.State.of("壞掉的").upto)
    }

    // ---- TA想看 ----

    @Test fun `she asks, the phone looks once and answers, and says why when it may not`() = runBlocking<Unit> {
        val answers = java.util.concurrent.CopyOnWriteArrayList<Json>()
        pc.ops["phone_answer"] = { body -> answers.add(body); pc.wants.removeIf { it["id"] == body["id"] }; mapOf("ok" to true) }
        paired()
        assertTrue(pc.asked.all { "wants" in (it["can"] as List<*>) })
        pc.wants.add(mapOf("id" to "w1", "what" to "calendar", "days" to 7))
        eventually("回了") { answers.any { it["id"] == "w1" } }
        assertEquals(mapOf("ok" to false, "why" to "permission"), answers.first { it["id"] == "w1" }["answer"])
        shadowOf(RuntimeEnvironment.getApplication()).grantPermissions(Manifest.permission.READ_CALENDAR)
        link.config.phonePaused = true
        assertEquals("off", link.phone.answer(mapOf("what" to "calendar"))["why"])
        link.config.phonePaused = false
        assertEquals("permission", link.phone.answer(mapOf("what" to "photo", "photo" to "3"))["why"])
        assertEquals("failed", link.phone.answer(mapOf("what" to "contacts"))["why"])
    }

    @Test fun `whole days stay on their own date and the same evening shows only the clock`() {
        val taipei = ZoneId.of("Asia/Taipei")
        val day = 86_400_000L
        val start = java.time.LocalDate.of(2026, 12, 31).toEpochDay() * day
        assertEquals("2026-12-31（整天）" to "", XlPhone.eventTimes(start, start + day, true, taipei))
        assertEquals("2026-12-31（整天）" to "2027-01-02", XlPhone.eventTimes(start, start + 3 * day, true, taipei))
        assertEquals("2026-12-31 19:00" to "21:30", XlPhone.eventTimes(start + 11 * 3_600_000, start + 13 * 3_600_000 + 1_800_000, false, taipei))
        assertEquals("2026-12-31 23:00" to "2027-01-01 01:00", XlPhone.eventTimes(start + 15 * 3_600_000, start + 17 * 3_600_000, false, taipei))
    }
}

/** 工坊的外觀：電腦給的那一包，放進手機前再看一次。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class LooksTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val looks = XlLooks(context)
    private val png = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A) + ByteArray(40)
    private val pack = """{"schema":1,"id":"x","canvas":{"w":48,"h":36},"scale":1,"anchor":{"x":24,"baseline":33},"contentBox":{"x":1,"y":1,"w":9,"h":9},
        "animations":{"idle":{"sheet":"待機 1.png","frameW":48,"frameH":36,"cols":1,"box":{"x":0,"y":0,"w":48,"h":36},"frames":[{"i":0,"ms":500}]}},"states":{"idle":["idle"]}}"""

    private fun zip(vararg files: Pair<String, ByteArray>) = File.createTempFile("look", ".zip").also { file ->
        java.util.zip.ZipOutputStream(file.outputStream()).use { out ->
            for ((name, data) in files) { out.putNextEntry(java.util.zip.ZipEntry(name)); out.write(data) }
        }
    }

    @Test fun `a good one is kept, worn, and can be taken off`() {
        assertTrue(looks.put(zip("pack.json" to pack.toByteArray(), "待機 1.png" to png), "airui-pixel", "小甲", "某人", "s1"))
        assertEquals("放好不等於換上", "", looks.worn)
        looks.wear("airui-pixel")
        assertEquals(mapOf("id" to "airui-pixel", "dir" to looks.folder("airui-pixel").path), XlLooks(context).state)
        assertEquals(listOf("小甲" to "某人"), looks.all().map { it["name"] to it["author"] })
        looks.drop("airui-pixel")
        assertEquals("拿掉正穿著的就回原本那隻", "", looks.worn)
        assertTrue(looks.all().isEmpty())
    }

    @Test fun `a bad one leaves the old one alone`() {
        assertTrue(looks.put(zip("pack.json" to pack.toByteArray(), "待機 1.png" to png), "a", "舊的", "", "s1"))
        for (bad in listOf(zip("pack.json" to pack.toByteArray(), "../../evil.png" to png), zip("pack.json" to "{}".toByteArray()),
            zip("pack.json" to pack.toByteArray(), "待機 1.png" to "MZ".toByteArray()), zip("x.png" to png)))
            assertFalse(looks.put(bad, "a", "新的", "", "s2"))
        assertFalse(looks.put(zip("pack.json" to pack.toByteArray()), "../a", "x", "", "s"))
        assertEquals(listOf<Any?>("舊的"), looks.all().map { it["name"] })
        looks.wear("沒有這個")
        assertEquals("", looks.worn)
    }
}
