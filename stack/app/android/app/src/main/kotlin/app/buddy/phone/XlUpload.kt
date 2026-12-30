package app.buddy.phone

import android.util.Base64
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.util.concurrent.atomic.AtomicLong

/** 電腦忙：等一下用同樣的編號再送。 */
class XlBusy : IOException("busy")

/**
 * 把一則訊息的檔案一塊一塊送到電腦。電腦記得收過哪幾塊，斷線、關掉 App 都從缺的接著送。
 *
 * [ask] 斷線丟 IOException；[going] 是他還要不要送；[moved] 是全部檔案加起來送了多少。
 */
class XlUpload(
    private val retryMs: Long,
    private val ask: suspend (path: String, body: Json) -> Json,
    private val going: suspend () -> Boolean,
    private val moved: (sent: Long, size: Long) -> Unit,
) {
    /** 他說不送了。 */
    class Stopped : IOException("stopped")

    /** 電腦說不行。[say] 是給他看的一句。 */
    class Refused(val why: String, val say: String) : IOException(why)

    /** 全部送完，回電腦給的檔案（順序一樣）。 */
    suspend fun send(files: List<Pair<Json, File>>): List<Json> {
        val size = files.sumOf { it.second.length() }
        var before = 0L
        return files.map { (about, file) ->
            one(about, file) { moved(before + it, size) }.also { before += file.length() }
        }
    }

    private suspend fun one(about: Json, file: File, moved: (Long) -> Unit): Json {
        val length = file.length()
        val begin = listOf("id", "kind", "name", "mime", "sha256").associateWith { about[it] } + ("size" to length)
        repeat(ROUNDS) {
            val opened = step("blob_begin", begin)
            val id = opened["file"] as? String ?: throw Refused("unknown", UNSURE)
            val missing = (opened["missing"] as? List<*>).orEmpty().mapNotNull { (it as? Number)?.toInt() }
                .filter { it >= 0 && it * XlFiles.PART < length }
            val sent = AtomicLong(length - missing.sumOf { size(it, length) })
            moved(sent.get())
            val whole = coroutineScope {
                val lanes = Semaphore(LANES)
                missing.map { part ->
                    async {
                        lanes.withPermit {
                            put(id, part, file, length).also { if (it) moved(sent.addAndGet(size(part, length))) }
                        }
                    }
                }.awaitAll().all { it }
            }
            // 編號過期、少一塊、對不起來：都用同一個編號從頭問一次，只會補缺的。
            if (whole) {
                val end = step("blob_end", mapOf("file" to id), again = setOf("not_found", "missing", "bad_sum"))
                @Suppress("UNCHECKED_CAST")
                if (end["ok"] == true) return end["file"] as? Json ?: throw Refused("unknown", UNSURE)
            }
        }
        throw Refused("broken", "檔案一直沒傳完整，再試一次")
    }

    private fun size(part: Int, length: Long) = minOf(XlFiles.PART, length - part * XlFiles.PART)

    /** 送一塊。編號已經過期回 false。 */
    private suspend fun put(id: String, part: Int, file: File, length: Long): Boolean {
        val data = ByteArray(size(part, length).toInt())
        RandomAccessFile(file, "r").use { it.seek(part * XlFiles.PART); it.readFully(data) }
        val body = mapOf("file" to id, "part" to part, "data" to Base64.encodeToString(data, Base64.NO_WRAP))
        return step("blob_put", body, again = setOf("not_found"))["ok"] == true
    }

    /** 問一次。忙就等一下再問同樣的；[again] 裡的原因交給外面處理，其他的就是不行。 */
    private suspend fun step(path: String, body: Json, again: Set<String> = emptySet()): Json {
        var waits = 0
        while (true) {
            if (!going()) throw Stopped()
            val reply = try {
                ask(path, body)
            } catch (error: XlHttpError) {
                when (error.code) {
                    404 -> throw Refused("unsupported", OLD)
                    413 -> throw Refused("too_big", TOO_BIG)
                    else -> throw error
                }
            }
            if (reply["ok"] == true || reply["why"] in again) return reply
            when (val why = reply["why"] as? String ?: "unknown") {
                "busy" -> if (++waits > BUSY) throw XlBusy() else delay(retryMs * waits)
                "unsupported" -> throw Refused(why, OLD)
                "too_big" -> throw Refused(why, reply["say"] as? String ?: TOO_BIG)
                else -> throw Refused(why, reply["say"] as? String ?: UNSURE)
            }
        }
    }

    companion object {
        /** 協定的上限：一則幾個、一個多大。 */
        const val MOST = 8
        const val LIMIT = 20L * 1024 * 1024
        const val TOO_BIG = "超過 20 MB，收不下"
        const val OLD = "電腦那邊還不能收檔案"
        private const val UNSURE = "電腦沒收下，再試一次"
        private const val ROUNDS = 3
        private const val LANES = 2
        private const val BUSY = 4
    }
}
