// 接續下載、比對雜湊的流程照 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/update/downloader.dart
// commit da15c4d81。改動：檔案從自己電腦的 blob_get 一塊一塊拿，用雜湊當檔名存在 App 自己的資料夾。
package app.buddy.phone

import android.util.Base64
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.util.UUID

/**
 * 聊天裡的圖、檔案、語音在手機上的那一份，檔名就是內容的 sha256，同一個檔只存一次。
 *
 * 拿過的一直留著：電腦上 24 小時或 30 天就清掉，之後只剩手機這份。
 */
class XlFiles(
    private val dir: File,
    private val scope: CoroutineScope,
    private val retryMs: Long,
    private val blob: suspend (id: String, part: Int) -> Json,
    private val moved: (sha256: String, got: Long, size: Long) -> Unit,
) {
    private val jobs = HashMap<String, Deferred<Json>>()

    fun kept(sha256: String): File? = File(dir, sha256).takeIf { sha256.matches(HASH) && it.isFile }

    /** [text] 裡提到的檔案，手機已經有的：雜湊對到路徑。 */
    fun keptIn(text: String): Map<String, String> = if ("sha256" !in text) emptyMap() else
        HASHES.findAll(text).map { it.value }.distinct().mapNotNull { kept(it) }.associate { it.name to it.path }

    /** 拿到了是 `{ok, path}`，沒拿到是 `{ok:false, why, say}`。同一個檔同時要幾次都只下載一份。 */
    suspend fun get(id: String, sha256: String, size: Long): Json {
        val hash = sha256.lowercase()
        if (!hash.matches(HASH)) return failed("broken", BROKEN)
        return synchronized(jobs) {
            jobs[hash] ?: scope.async {
                try {
                    kept(hash)?.let { mapOf("ok" to true, "path" to it.path) } ?: fetch(id, hash, size)
                } catch (_: IOException) {
                    failed("storage", "手機存不下這個檔案，清一點空間再試。")
                } finally {
                    synchronized(jobs) { jobs.remove(hash) }
                }
            }.also { jobs[hash] = it }
        }.await()
    }

    /** 他要傳的檔案收進來一份，圖片順便整理（[XlImages]）。回 `{ok, path, file}`，`file` 是協定的格式。 */
    fun take(source: File, name: String, mime: String): Json {
        dir.mkdirs()
        val temporary = File(dir, "${UUID.randomUUID()}.part")
        try {
            if (!source.isFile) return failed("missing", "這個檔案讀不到")
            val image = if (mime.startsWith("image/") && !mime.startsWith("image/svg")) XlImages.clean(source, temporary) else null
            if (image == null) {
                if (source.length() > XlUpload.LIMIT) return failed("too_big", XlUpload.TOO_BIG)
                source.copyTo(temporary, overwrite = true)
            }
            val size = temporary.length()
            if (size > XlUpload.LIMIT) return failed("too_big", XlUpload.TOO_BIG)
            if (size == 0L) return failed("empty", "這個檔案是空的")
            val sha256 = temporary.sha256()
            val whole = File(dir, sha256)
            if (!whole.isFile && !temporary.renameTo(whole)) throw IOException("rename")
            whole.setLastModified(System.currentTimeMillis())
            val file = mapOf("id" to UUID.randomUUID().toString(), "kind" to if (image == null) "file" else "image",
                "name" to if (image == null) shortName(name) else shortName(name.replaceAfterLast('.', EXTENSIONS.getValue(image.mime),
                    "$name.${EXTENSIONS.getValue(image.mime)}")),
                "mime" to (image?.mime ?: mime), "size" to size, "sha256" to sha256, "w" to image?.width, "h" to image?.height)
            return mapOf("ok" to true, "path" to whole.path, "file" to file)
        } catch (_: IOException) {
            return failed("storage", "手機存不下這個檔案，清一點空間再試。")
        } catch (_: OutOfMemoryError) {
            return failed("too_big", "這張圖太大，手機處理不了")
        } finally {
            temporary.delete()
        }
    }

    private suspend fun fetch(id: String, sha256: String, size: Long): Json {
        dir.mkdirs()
        val part = File(dir, "$sha256.part")
        if (dir.usableSpace < size + SPARE) return failed("storage", "手機空間不夠，清一點空間再試。")
        // 上次中途被關掉可能只寫了半塊：退回整塊的位置。
        var got = part.length() / PART * PART
        RandomAccessFile(part, "rw").use { it.setLength(got) }
        var total = size
        var misses = 0
        var asked = false
        while (got < total || (!asked && got == 0L)) {
            val answer = blob(id, (got / PART).toInt())
            if (answer["ok"] != true) {
                val why = answer["why"] as? String ?: "unknown"
                // 斷線和忙是一時的，等一下再要同一塊；拿到的留著，下次從這裡接。
                if (why in listOf("network", "busy") && ++misses <= TRIES) { delay(retryMs * misses); continue }
                if (why == "not_found") part.delete()
                return failed(why, if (why == "not_found") "檔案過期了" else answer["say"] as? String ?: "電腦現在給不了，等一下再試")
            }
            misses = 0
            asked = true
            total = (answer["size"] as? Number)?.toLong() ?: total
            val data = try { Base64.decode(answer["data"] as? String ?: "", Base64.DEFAULT) } catch (_: IllegalArgumentException) { ByteArray(0) }
            if (total > MAX || data.size.toLong() != minOf(PART, total - got)) {
                part.delete()
                return failed("broken", BROKEN)
            }
            part.appendBytes(data)
            got += data.size
            moved(sha256, got, total)
        }
        if (part.sha256() != sha256) {
            part.delete()
            return failed("broken", BROKEN)
        }
        val whole = File(dir, sha256)
        if (!part.renameTo(whole)) throw IOException("rename")
        return mapOf("ok" to true, "path" to whole.path)
    }

    /** 沒有哪一則還用得到的，過了 [SWEEP_DAYS] 天就清掉（月曆的照片、換掉的卡片圖）。[used] 看聊天裡還有沒有。 */
    suspend fun sweep(used: suspend (sha256: String) -> Boolean) {
        val old = System.currentTimeMillis() - SWEEP_DAYS * 24 * 3600 * 1000
        for (file in dir.listFiles().orEmpty()) {
            if (file.lastModified() < old && !used(file.name.removeSuffix(".part"))) file.delete()
        }
    }

    fun clear() { dir.deleteRecursively() }

    private fun failed(why: String, say: String): Json = mapOf("ok" to false, "why" to why, "say" to say)

    companion object {
        /** 協定定的一塊大小。 */
        const val PART = 512 * 1024L
        private const val TRIES = 3
        private const val SWEEP_DAYS = 7L
        private const val SPARE = 8L * 1024 * 1024

        /** 電腦最多給 25 MB 上下；數字怪的不要一直寫到手機滿。 */
        private const val MAX = 64L * 1024 * 1024
        private const val BROKEN = "檔案沒拿完整，再試一次"
        private val EXTENSIONS = mapOf("image/jpeg" to "jpg", "image/png" to "png", "image/gif" to "gif", "image/webp" to "webp")

        /** 檔名太長就從中間縮，副檔名留著，不把一個表情切成一半。 */
        internal fun shortName(name: String): String {
            val dot = name.lastIndexOf('.').takeIf { it > 0 && name.length - it <= 12 } ?: name.length
            val room = NAME - (name.length - dot)
            if (dot <= room) return name
            val cut = java.text.BreakIterator.getCharacterInstance().run { setText(name); if (isBoundary(room)) room else preceding(room) }
            return name.substring(0, cut) + name.substring(dot)
        }

        private const val NAME = 100
        private val HASH = Regex("[0-9a-f]{64}")
        private val HASHES = Regex("(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
    }
}

fun File.sha256(): String {
    val digest = MessageDigest.getInstance("SHA-256")
    inputStream().use { input ->
        val buffer = ByteArray(1 shl 16)
        while (true) { val n = input.read(buffer); if (n < 0) break; digest.update(buffer, 0, n) }
    }
    return digest.digest().joinToString("") { "%02x".format(it) }
}
