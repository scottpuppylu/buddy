// 讀別的 App 給的檔案，搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go
// app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/share/SharePlugin.kt、ShareNames.kt，commit da15c4d81。
// 改動：只留「問名字和大小、複製成暫存檔」；圖片另外由 XlImages 處理；選檔案和分享進來都走這裡。
package app.buddy.phone

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import java.io.File
import java.io.IOException
import java.util.UUID

/** 別的 App 給的一個檔案（`content:`）。 */
class XlIncoming(private val context: Context, private val uri: Uri) {
    class TooBig : IOException("too_big")

    private var shown: String? = null
    private var size = -1L

    init {
        try {
            context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use {
                if (it.moveToFirst()) {
                    val n = it.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    val s = it.getColumnIndex(OpenableColumns.SIZE)
                    if (n >= 0 && !it.isNull(n)) shown = it.getString(n)
                    if (s >= 0 && !it.isNull(s)) size = it.getLong(s)
                }
            }
        } catch (_: Exception) {
            // 有些 App 只給讀內容，不回答名字和大小。
        }
    }

    /** [fallback] 是整包分享標的類型，`image/` 加星號那種不算。 */
    fun mime(fallback: String? = null): String =
        runCatching { context.contentResolver.getType(uri) }.getOrNull()
            ?: fallback?.takeUnless { '*' in it } ?: "application/octet-stream"

    fun name(mime: String): String {
        val name = (shown ?: uri.lastPathSegment)?.substringAfterLast('/')?.trim()?.ifEmpty { null } ?: when {
            mime.startsWith("image/") -> "圖片"
            mime.startsWith("video/") -> "影片"
            mime.startsWith("audio/") -> "聲音"
            else -> "檔案"
        }
        val dot = name.lastIndexOf('.')
        if (dot > 0 && dot < name.length - 1) return name
        return MimeTypeMap.getSingleton().getExtensionFromMimeType(mime)?.let { "$name.$it" } ?: name
    }

    /** 複製到暫存區。大圖會先縮小再送，所以圖片放寬到 [IMAGE_LIMIT]。 */
    fun copy(mime: String): File {
        val limit = if (mime.startsWith("image/")) IMAGE_LIMIT else XlUpload.LIMIT
        if (size > limit) throw TooBig()
        val target = File(context.cacheDir, "in-${UUID.randomUUID()}")
        try {
            val input = context.contentResolver.openInputStream(uri) ?: throw IOException("open")
            input.use { from ->
                target.outputStream().use { to ->
                    val buffer = ByteArray(64 * 1024)
                    var copied = 0L
                    while (true) {
                        val read = from.read(buffer)
                        if (read < 0) break
                        copied += read
                        if (copied > limit) throw TooBig()
                        to.write(buffer, 0, read)
                    }
                }
            }
            return target
        } catch (error: Exception) {
            target.delete()
            throw error as? IOException ?: IOException(error)
        }
    }

    companion object {
        private const val IMAGE_LIMIT = 64L * 1024 * 1024

        /**
         * 只收別的 App 的 `content:`。目的：不讓別的 App 借「分享」叫這個 App 把自己的私人檔案（金鑰、對話）附上去。
         * 相簿、檔案管理、雲端硬碟、瀏覽器給的都是 `content:`，照收。
         */
        fun readable(uri: Uri, own: String): Boolean {
            if (uri.scheme?.lowercase() != "content") return false
            val authority = uri.authority?.substringAfterLast('@') ?: return false
            return authority.split(';').none { it == own || it.startsWith("$own.") }
        }
    }
}
