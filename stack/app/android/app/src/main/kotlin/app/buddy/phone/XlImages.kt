// 縮圖、轉正的流程搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/share/ShareImages.kt
// commit da15c4d81。改動：讀檔案不讀 Uri；照片一律重新編碼，拍照的位置、時間、手機型號不會跟著送出去（DSH 尺寸剛好的原樣送）；
// WebP 只拿掉附註，動圖不會變成一張；很大的截圖改用 JPEG。
package app.buddy.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.media.ExifInterface
import android.os.Build
import androidx.annotation.RequiresApi
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.max
import kotlin.math.roundToInt

/** 他要傳的圖，送出前整理成可以送的樣子。 */
internal object XlImages {
    const val MAX_SIDE = 2560
    private const val QUALITY = 88

    /** 整張截圖用 PNG 很清楚，但相機 App 存的 PNG 會到幾十 MB：超過這個、又沒有透明的改用 JPEG。 */
    private const val PNG_BYTES = 5L * 1024 * 1024

    class Clean(val mime: String, val width: Int, val height: Int)

    /** 長邊不超過 [MAX_SIDE]，比例不變。 */
    fun fit(width: Int, height: Int): Pair<Int, Int> {
        val long = max(width, height)
        if (long <= MAX_SIDE) return width to height
        val scale = MAX_SIDE.toDouble() / long
        return max(1, (width * scale).roundToInt()) to max(1, (height * scale).roundToInt())
    }

    /** 把 [source] 整理好寫到 [target]。手機解不開的回 null，那就當一般檔案。 */
    fun clean(source: File, target: File): Clean? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(source.path, bounds)
        val width = bounds.outWidth
        val height = bounds.outHeight
        val mime = bounds.outMimeType ?: return null
        if (width <= 0 || height <= 0) return null
        if (mime == "image/gif") {
            source.copyTo(target, overwrite = true)
            return Clean(mime, width, height)
        }
        if (mime == "image/webp" && fit(width, height) == width to height) {
            webpWithoutNotes(source.readBytes())?.let { target.writeBytes(it); return Clean(mime, width, height) }
        }
        val bitmap = (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) decodeP(source) else decodeLegacy(source, width, height))
            ?: return null
        try {
            var png = bitmap.hasAlpha() || mime == "image/png"
            write(bitmap, png, target)
            if (png && !bitmap.hasAlpha() && target.length() > PNG_BYTES) {
                png = false
                write(bitmap, false, target)
            }
            return Clean(if (png) "image/png" else "image/jpeg", bitmap.width, bitmap.height)
        } finally {
            bitmap.recycle()
        }
    }

    private fun write(bitmap: Bitmap, png: Boolean, target: File) {
        val done = target.outputStream().use {
            bitmap.compress(if (png) Bitmap.CompressFormat.PNG else Bitmap.CompressFormat.JPEG, QUALITY, it)
        }
        if (!done) throw java.io.IOException("compress")
    }

    /** WebP 拿掉拍攝資訊（EXIF、XMP 兩種區塊），畫面一個位元都不動。看不懂的格式回 null。 */
    internal fun webpWithoutNotes(bytes: ByteArray): ByteArray? {
        fun name(at: Int) = String(bytes, at, 4, Charsets.ISO_8859_1)
        if (bytes.size < 20 || name(0) != "RIFF" || name(8) != "WEBP") return null
        val out = java.io.ByteArrayOutputStream(bytes.size)
        out.write(bytes, 0, 12)
        val little = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        var at = 12
        while (at + 8 <= bytes.size) {
            val size = little.getInt(at + 4)
            if (size < 0 || size > bytes.size - at - 8) return null
            val end = minOf(bytes.size, at + 8 + size + (size and 1))
            when (name(at)) {
                "EXIF", "XMP " -> Unit
                "VP8X" -> out.write(bytes.copyOfRange(at, end).also { it[8] = (it[8].toInt() and 0x0C.inv()).toByte() })
                else -> out.write(bytes, at, end - at)
            }
            at = end
        }
        return out.toByteArray().also { ByteBuffer.wrap(it).order(ByteOrder.LITTLE_ENDIAN).putInt(4, it.size - 8) }
    }

    @RequiresApi(Build.VERSION_CODES.P)
    private fun decodeP(source: File): Bitmap? = try {
        ImageDecoder.decodeBitmap(ImageDecoder.createSource(source)) { decoder, info, _ ->
            val (w, h) = fit(info.size.width, info.size.height)
            decoder.setTargetSize(w, h)
            decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
        }
    } catch (_: java.io.IOException) { null }

    /** Android 8：先大略縮小，再照拍攝方向轉正。 */
    private fun decodeLegacy(source: File, width: Int, height: Int): Bitmap? {
        var sample = 1
        while (max(width, height) / (sample * 2) >= MAX_SIDE) sample *= 2
        val decoded = BitmapFactory.decodeFile(source.path, BitmapFactory.Options().apply { inSampleSize = sample }) ?: return null
        val matrix = Matrix().apply {
            val (fw, fh) = fit(decoded.width, decoded.height)
            postScale(fw.toFloat() / decoded.width, fh.toFloat() / decoded.height)
        }
        upright(matrix, orientation(source))
        if (matrix.isIdentity) return decoded
        val turned = Bitmap.createBitmap(decoded, 0, 0, decoded.width, decoded.height, matrix, true)
        if (turned !== decoded) decoded.recycle()
        return turned
    }

    private fun orientation(source: File): Int = try {
        ExifInterface(source.path).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
    } catch (_: java.io.IOException) { ExifInterface.ORIENTATION_NORMAL }

    /** 上下翻是轉半圈再左右翻；另外兩種是轉四分之一圈再翻。 */
    private fun upright(matrix: Matrix, orientation: Int) {
        val (degrees, mirror) = when (orientation) {
            ExifInterface.ORIENTATION_ROTATE_90 -> 90 to false
            ExifInterface.ORIENTATION_ROTATE_180 -> 180 to false
            ExifInterface.ORIENTATION_ROTATE_270 -> 270 to false
            ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> 0 to true
            ExifInterface.ORIENTATION_FLIP_VERTICAL -> 180 to true
            ExifInterface.ORIENTATION_TRANSPOSE -> 90 to true
            ExifInterface.ORIENTATION_TRANSVERSE -> 270 to true
            else -> 0 to false
        }
        if (degrees != 0) matrix.postRotate(degrees.toFloat())
        if (mirror) matrix.postScale(-1f, 1f)
    }
}
