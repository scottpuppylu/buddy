// 接續下載、比對雜湊的流程照 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/update/downloader.dart
// 和 app/lib/state/update_state.dart，commit da15c4d81。改動：檔案從自己電腦的 blob_get 一塊一塊拿，不走網址和鏡像；沒有差分包。
package app.buddy.phone

import android.content.Context
import android.content.Intent
import android.util.Base64
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile

/** 系統安裝的那一段，測試換成假的。 */
interface XlInstaller {
    fun canRequestInstalls(): Boolean
    fun openInstallPermission(launcher: Context?): Boolean
    fun inspect(apk: File): Map<String, Any?>
    fun install(apk: File, confirm: (Intent) -> Boolean, onResult: (Map<String, Any?>) -> Unit)
}

/** App 內更新：電腦說有新版 → 一塊一塊下載 → 比對雜湊和簽章 → 叫出系統的安裝畫面。 */
class XlUpdater(
    private val link: XlLink,
    private val dir: File,
    val code: Long,
    private val installer: XlInstaller,
    private val scope: CoroutineScope,
    private val retryMs: Long = 2_000,
) {
    enum class Phase { IDLE, LOADING, CHECKING, PERMISSION, INSTALLING, READY, FAILED }

    @Volatile var phase = Phase.IDLE
        private set
    @Volatile var got = 0L
        private set
    @Volatile var say = ""
        private set
    private var job: Job? = null

    private class Offer(val code: Long, val size: Long, val sha256: String, val file: String)

    private class Stop(val say: String) : Exception()

    /** 電腦上有比手機新的才算。 */
    private fun offer(): Offer? {
        val app = link.config.about["app"] as? Map<*, *> ?: return null
        val offer = Offer((app["code"] as? Number)?.toLong() ?: return null, (app["size"] as? Number)?.toLong() ?: return null,
            (app["sha256"] as? String)?.lowercase() ?: return null, app["file"] as? String ?: return null)
        return offer.takeIf { it.code > code && it.size > 0 && it.sha256.matches(HASH) }
    }

    @Synchronized fun start(confirm: (Intent) -> Boolean, launcher: () -> Context?) {
        // 系統的安裝畫面被關掉時有些手機不回報，所以「安裝中」可以再按一次。
        if (job?.isActive == true) return
        job = scope.launch {
            try {
                val offer = offer() ?: throw Stop("沒有新的版本")
                val apk = fetch(offer)
                if (!installer.canRequestInstalls()) {
                    val opened = installer.openInstallPermission(launcher())
                    return@launch set(Phase.PERMISSION, if (opened) "" else "到系統設定裡找到這個 App，允許「安裝不明應用程式」，再回來按安裝。")
                }
                set(Phase.INSTALLING)
                installer.install(apk, confirm) { result -> finished(result["status"] as? String, apk) }
            } catch (stop: Stop) {
                set(Phase.FAILED, stop.say)
            } catch (_: IOException) {
                set(Phase.FAILED, "手機存不下安裝檔，清一點空間再試。")
            }
        }
    }

    /** 從手機設定回來：剛才停在等他允許，現在允許了就接著裝，不用再按一次。 */
    fun back(confirm: (Intent) -> Boolean, launcher: () -> Context?) {
        if (phase == Phase.PERMISSION && installer.canRequestInstalls()) start(confirm, launcher)
    }

    /** 不下載了。已經拿到的留著，下次從斷的地方接。 */
    @Synchronized fun cancel() {
        if (phase != Phase.LOADING) return
        val was = job ?: return
        job = scope.launch { was.cancelAndJoin(); set(Phase.IDLE) }
    }

    /** 已經是新版了就把安裝檔清掉。 */
    fun tidy() { if (offer() == null && job?.isActive != true) dir.deleteRecursively() }

    private suspend fun fetch(offer: Offer): File {
        dir.mkdirs()
        val apk = File(dir, "${offer.sha256}.apk")
        val part = File(dir, "${offer.sha256}.part")
        dir.listFiles()?.forEach { if (it != apk && it != part) it.delete() }
        if (!apk.exists()) {
            if (dir.usableSpace < (offer.size - part.length()) + offer.size) {
                throw Stop("手機空間不夠，要清出大約 ${offer.size * 2 / 1_000_000 + 1} MB 再試。")
            }
            download(offer, part)
            set(Phase.CHECKING)
            if (part.sha256() != offer.sha256) {
                part.delete()
                throw Stop("下載的檔案和電腦上的不一樣，已經刪掉了。再按一次重新下載。")
            }
            if (!part.renameTo(apk)) throw IOException("rename")
        } else {
            set(Phase.CHECKING)
        }
        val about = installer.inspect(apk)
        val wrong = when {
            about["valid"] != true || about["samePackage"] != true -> "下載到的不是這個 App 的安裝檔，已經刪掉了。"
            about["signatureMatches"] != true -> "這個安裝檔的簽章和手機上的不一樣，不裝。"
            (about["versionCode"] as? Number)?.toLong() != offer.code -> "安裝檔的版本和電腦說的不一樣，不裝。"
            else -> null
        } ?: return apk
        apk.delete()
        throw Stop(wrong)
    }

    private suspend fun download(offer: Offer, part: File) {
        // 上次中途被關掉可能只寫了半塊：退回整塊的位置。
        val whole = part.length().coerceAtMost(offer.size) / XlFiles.PART * XlFiles.PART
        RandomAccessFile(part, "rw").use { it.setLength(whole) }
        got = whole
        set(Phase.LOADING)
        var misses = 0
        while (got < offer.size) {
            val answer = link.blob(offer.file, (got / XlFiles.PART).toInt())
            if (answer["ok"] != true) {
                // 斷線和忙是一時的，等一下再要同一塊；其他的再試也一樣。
                if (answer["why"] in listOf("network", "busy") && ++misses <= TRIES) { delay(retryMs * misses); continue }
                if (answer["why"] == "not_found") {
                    link.lookAgain()
                    throw Stop("電腦上的安裝檔換了，等一下再按一次。")
                }
                throw Stop(if (answer["why"] == "network") "斷線了。再按一次會從斷的地方接著下載。"
                    else answer["say"] as? String ?: "電腦現在給不了安裝檔，等一下再試。")
            }
            misses = 0
            val data = try { Base64.decode(answer["data"] as? String ?: "", Base64.DEFAULT) } catch (_: IllegalArgumentException) { ByteArray(0) }
            if (data.size.toLong() != minOf(XlFiles.PART, offer.size - got)) throw Stop("電腦給的安裝檔不完整，等一下再試。")
            part.appendBytes(data)
            got += data.size
            set(Phase.LOADING)
        }
    }

    private fun finished(status: String?, apk: File) = when (status) {
        "success" -> set(Phase.IDLE)
        "aborted" -> set(Phase.READY, "還沒裝。安裝檔留著，隨時可以再裝。")
        "blocked" -> set(Phase.FAILED, "手機的安全檢查擋下來了。要在系統跳出的畫面按允許。")
        "storage" -> set(Phase.FAILED, "手機空間不夠，清一點空間再試。")
        "signature" -> set(Phase.FAILED, "這個安裝檔的簽章和手機上的不一樣，不能直接更新。")
        "downgrade" -> set(Phase.FAILED, "手機上的版本比這個還新。")
        "incompatible" -> set(Phase.FAILED, "這個安裝檔不能用在這支手機上。")
        "invalid" -> { apk.delete(); set(Phase.FAILED, "安裝檔壞了，已經刪掉。再按一次重新下載。") }
        else -> set(Phase.FAILED, "沒有裝成，可以再試一次。")
    }

    private fun set(next: Phase, say: String = "") {
        phase = next
        this.say = say
        link.listeners.forEach { it.stateChanged() }
    }

    companion object {
        private const val TRIES = 5
        private val HASH = Regex("[0-9a-f]{64}")

        @Volatile private var instance: XlUpdater? = null

        fun get(context: Context): XlUpdater = instance ?: synchronized(this) {
            instance ?: context.applicationContext.let { app ->
                XlUpdater(XlLink.get(app), File(app.cacheDir, "update"),
                    ApkInstaller.versionCodeOf(app.packageManager.getPackageInfo(app.packageName, 0)), ApkInstaller(app),
                    CoroutineScope(SupervisorJob() + Dispatchers.IO))
            }.also { instance = it; it.tidy() }
        }
    }
}
