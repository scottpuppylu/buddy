package app.buddy.phone

import android.content.Context
import android.content.Intent
import androidx.room.Room
import com.nimbusds.jose.util.Base64
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import java.io.File
import java.security.MessageDigest

@RunWith(RobolectricTestRunner::class)
class UpdateTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val pc = FakePc()
    private val db = Room.inMemoryDatabaseBuilder(context, XlDatabase::class.java).build()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val dir = File(context.cacheDir, "update")
    /** 兩塊半。 */
    private val apk = ByteArray(1_300_000) { (it * 31 + it / 7).toByte() }
    private var served = apk
    private val asked = java.util.concurrent.CopyOnWriteArrayList<Int>()
    @Volatile private var drop = -1
    private lateinit var link: XlLink

    private class Installer : XlInstaller {
        var allowed = true
        var about = mapOf<String, Any?>("valid" to true, "samePackage" to true, "signatureMatches" to true, "versionCode" to 9L)
        var result = "aborted"
        val installed = mutableListOf<ByteArray>()
        var opened = 0
        override fun canRequestInstalls() = allowed
        override fun openInstallPermission(launcher: Context?): Boolean { opened++; return true }
        override fun inspect(apk: File) = about
        override fun install(apk: File, confirm: (Intent) -> Boolean, onResult: (Map<String, Any?>) -> Unit) {
            installed.add(apk.readBytes())
            onResult(mapOf("status" to result))
        }
    }

    private val installer = Installer()

    private fun updater(code: Long = 4) = XlUpdater(link, dir, code, installer, scope, retryMs = 1)

    private fun XlUpdater.run(): XlUpdater.Phase {
        start({ true }, { null })
        val ends = System.currentTimeMillis() + 10_000
        do Thread.sleep(20) while (phase in listOf(XlUpdater.Phase.LOADING, XlUpdater.Phase.CHECKING, XlUpdater.Phase.IDLE,
                XlUpdater.Phase.INSTALLING) && System.currentTimeMillis() < ends)
        return phase
    }

    @Before fun start() {
        pc.server.start()
        link = XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(), notify = { _, _ -> }, scope = scope)
        runBlocking { assertNull(link.pair(pc.link())) }
        val sha = MessageDigest.getInstance("SHA-256").digest(apk).joinToString("") { "%02x".format(it) }
        link.config.about = mapOf("app" to mapOf("version" to "0.3.0", "code" to 9, "size" to apk.size, "sha256" to sha, "file" to "f_1"))
        pc.ops["blob_get"] = { body ->
            val part = (body["part"] as Number).toInt().also { asked.add(it) }
            val at = part * XlFiles.PART.toInt()
            if (part == drop) mapOf("ok" to false, "why" to "busy", "say" to "忙")
            else mapOf("ok" to true, "id" to body["id"], "part" to part, "parts" to 3, "size" to apk.size, "sha256" to sha,
                "data" to Base64.encode(served.copyOfRange(at, minOf(served.size, at + XlFiles.PART.toInt()))).toString())
        }
    }

    @After fun stop() { scope.cancel(); pc.server.close(); db.close(); dir.deleteRecursively() }

    @Test fun `it downloads, checks, and hands the same bytes to the system`() {
        assertEquals(XlUpdater.Phase.READY, updater().run())
        assertTrue(installer.installed.single().contentEquals(apk))
        assertEquals(listOf(0, 1, 2), asked.toList())
        assertEquals("取消安裝後不用重下", XlUpdater.Phase.READY, updater().also { installer.result = "aborted" }.run())
        assertEquals(3, asked.size)
    }

    @Test fun `a drop keeps what arrived and goes on from there, even if half a part was written`() {
        drop = 1
        assertEquals(XlUpdater.Phase.FAILED, updater().run())
        File(dir, dir.list()!!.single()).appendBytes(ByteArray(100))
        drop = -1
        asked.clear()
        assertEquals(XlUpdater.Phase.READY, updater().run())
        assertEquals(listOf(1, 2), asked.toList())
        assertTrue(installer.installed.single().contentEquals(apk))
    }

    @Test fun `bytes that do not match are thrown away and never installed`() {
        served = apk.clone().also { it[5] = (it[5] + 1).toByte() }
        assertEquals(XlUpdater.Phase.FAILED, updater().run())
        assertEquals(0, installer.installed.size)
        assertEquals(0, dir.list()!!.size)
    }

    @Test fun `another signature, another app or another version is not installed`() {
        for (wrong in listOf("signatureMatches" to false, "signatureMatches" to null, "samePackage" to false, "valid" to false,
            "versionCode" to 8L)) {
            installer.about = installer.about + ("valid" to true) + ("samePackage" to true) + ("signatureMatches" to true) +
                ("versionCode" to 9L) + wrong
            assertEquals("$wrong", XlUpdater.Phase.FAILED, updater().run())
        }
        assertEquals(0, installer.installed.size)
    }

    @Test fun `without the permission it opens the system page, then installs without downloading again`() {
        installer.allowed = false
        val updater = updater()
        assertEquals(XlUpdater.Phase.PERMISSION, updater.run())
        assertEquals(1, installer.opened)
        updater.back({ true }, { null })                       // 回來了但還沒允許：不動
        assertEquals(XlUpdater.Phase.PERMISSION, updater.phase)
        installer.allowed = true
        asked.clear()
        updater.back({ true }, { null })                       // 允許了：自己接著裝，不用再按
        val ends = System.currentTimeMillis() + 5_000
        while (updater.phase != XlUpdater.Phase.READY && System.currentTimeMillis() < ends) Thread.sleep(20)
        assertEquals(1, installer.installed.size)
        assertEquals(0, asked.size)
        updater.back({ true }, { null })                       // 之後每次回到畫面都不會又裝一次
        assertEquals(1, installer.installed.size)
    }

    @Test fun `nothing newer means nothing to do, and the old file is cleaned up`() {
        dir.mkdirs(); File(dir, "old.apk").writeText("x")
        val updater = updater(code = 9)
        updater.tidy()
        assertEquals(false, dir.exists())
        assertEquals(XlUpdater.Phase.FAILED, updater.run())
        assertEquals("沒有新的版本", updater.say)
        assertEquals(0, asked.size)
    }
}
