package app.buddy.phone

import android.content.Context
import androidx.core.content.edit
import com.nimbusds.jose.util.JSONObjectUtils
import app.buddy.phone.pet.PetPack
import app.buddy.phone.pet.PetPackException
import java.io.File
import java.io.IOException
import java.util.zip.ZipInputStream

/**
 * 聊天頁和浮著的那隻小的，換成工坊的外觀。檔案一律跟他的電腦拿（電腦已經檢查過、重新打包過），這裡再看一次才放進去。
 *
 * 一個外觀一個資料夾：`files/looks/<id>/`，裡面只有 pack.json、它用到的圖，和自己寫的 look.json（名稱、作者）。
 */
class XlLooks(private val root: File, private val prefs: android.content.SharedPreferences) {
    constructor(context: Context) : this(File(context.filesDir, "looks"), context.getSharedPreferences("look", Context.MODE_PRIVATE))

    /** 現在穿的；空的是原本那隻。 */
    val worn: String get() = prefs.getString("pet", "").orEmpty().takeIf { it.isNotEmpty() && folder(it).isDirectory }.orEmpty()

    fun folder(id: String) = File(root, id)

    val state: Map<String, Any?> get() = worn.let { mapOf("id" to it, "dir" to if (it.isEmpty()) "" else folder(it).path) }

    /** 已經拿下來的，新的在前。 */
    fun all(): List<Map<String, Any?>> = root.listFiles { file -> file.isDirectory && ID.matches(file.name) }.orEmpty()
        .sortedByDescending { it.lastModified() }.mapNotNull { folder ->
            val about = try { JSONObjectUtils.parse(File(folder, ABOUT).readText()) } catch (_: Exception) { return@mapNotNull null }
            mapOf("id" to folder.name, "name" to about["name"], "author" to about["author"], "sha" to about["sha"], "dir" to folder.path)
        }

    fun wear(id: String) {
        if (id.isEmpty() || ID.matches(id) && folder(id).isDirectory) prefs.edit(commit = true) { putString("pet", id) }
    }

    fun drop(id: String) {
        if (!ID.matches(id)) return
        if (worn == id) wear("")
        folder(id).deleteRecursively()
    }

    /** 把電腦給的那一包放進來。放好回 true；有一個不對就整包不要，原本的留著。 */
    @Synchronized fun put(zip: File, id: String, name: String, author: String, sha: String): Boolean {
        if (!ID.matches(id) || id.length > 80) return false
        val fresh = File(root, ".new")
        fresh.deleteRecursively()
        try {
            if (!fresh.mkdirs()) return false
            unpack(zip, fresh)
            PetPack.parse(File(fresh, "pack.json").readText())
            File(fresh, ABOUT).writeText(JSONObjectUtils.toJSONString(mapOf("id" to id, "name" to name, "author" to author, "sha" to sha)))
            folder(id).deleteRecursively()
            return fresh.renameTo(folder(id))
        } catch (_: IOException) {
            return false
        } catch (_: PetPackException) {
            return false
        } finally {
            fresh.deleteRecursively()
        }
    }

    private fun unpack(zip: File, into: File) {
        var total = 0L
        var count = 0
        ZipInputStream(zip.inputStream().buffered()).use { from ->
            while (true) {
                val entry = from.nextEntry ?: break
                if (entry.name != "pack.json" && !SHEET.matches(entry.name) || ++count > MOST) throw IOException("name")
                val file = File(into, entry.name)
                file.outputStream().use { out ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val n = from.read(buffer)
                        if (n < 0) break
                        total += n
                        if (total > BYTES) throw IOException("size")
                        out.write(buffer, 0, n)
                    }
                }
                if (entry.name != "pack.json" && !isPng(file)) throw IOException("png")
            }
        }
    }

    private fun isPng(file: File) = file.inputStream().use { from -> ByteArray(8).let { from.read(it) == 8 && it.contentEquals(PNG) } }

    companion object {
        private const val ABOUT = "look.json"
        private const val MOST = 65
        private const val BYTES = 50L * 1024 * 1024
        private val ID = Regex("[a-z0-9]+(?:-[a-z0-9]+)*")
        private val SHEET = Regex("[^/\\\\\\p{Cntrl}:*?\"<>|.][^/\\\\\\p{Cntrl}:*?\"<>|]{0,119}")
        private val PNG = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)
    }
}
