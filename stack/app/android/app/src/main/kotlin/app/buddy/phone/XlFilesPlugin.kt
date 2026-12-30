// 打開、存到手機、要權限的流程搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/files/FilesPlugin.kt
// commit da15c4d81。改動：圖片存進相簿（Pictures）、其他存 Download；多了分享；拿掉它的容器路徑、輸出資料夾清單和 PDF 預覽；
// targetSdk 36 不必再補 Android 10 以上的舊權限。
package app.buddy.phone

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import androidx.core.content.FileProvider
import io.flutter.embedding.engine.plugins.FlutterPlugin
import io.flutter.embedding.engine.plugins.activity.ActivityAware
import io.flutter.embedding.engine.plugins.activity.ActivityPluginBinding
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import io.flutter.plugin.common.PluginRegistry
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING

/** 給別的 App 看我們檔案的唯一出口；只有 cache/open 底下的副本，看完就過期。 */
class XlFileProvider : FileProvider()

/**
 * 已經在手機上的檔案，交給別的 App 或存出去。都是他按了才做。
 *
 * - `open {path, name, mime}`、`share {path, name, mime}` → null
 * - `levels {path}` → 這段語音每 40 毫秒多大聲（0 到 1）；解不開是 null
 * - `save {path, name, mime}` → 存到哪裡（`Pictures/<TA的名字>/x.jpg`）
 *
 * 錯誤：`missing` 檔案不在、`no_app` 沒有 App 能開、`permission` 沒給權限、`failed`。
 */
class XlFilesPlugin : FlutterPlugin, ActivityAware, PluginRegistry.RequestPermissionsResultListener {
    private lateinit var context: Context
    private lateinit var method: MethodChannel
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var activity: ActivityPluginBinding? = null
    private var asked: ((granted: Boolean) -> Unit)? = null

    override fun onAttachedToEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        context = binding.applicationContext
        method = MethodChannel(binding.binaryMessenger, "app.buddy.phone/files").also { it.setMethodCallHandler(::onCall) }
        scope.launch(Dispatchers.IO) { tidy(openDir()) }
    }

    override fun onDetachedFromEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        method.setMethodCallHandler(null)
        scope.cancel()
    }

    private fun onCall(call: MethodCall, result: MethodChannel.Result) {
        val file = File(call.argument<String>("path").orEmpty())
        if (!file.isFile) return result.error("missing", null, null)
        val name = safeName(call.argument<String>("name") ?: file.name)
        val mime = mimeOf(call.argument<String>("mime"), name)
        when (call.method) {
            "levels" -> scope.launch { result.success(withContext(Dispatchers.IO) { XlLoudness.of(file.path) }) }
            "open" -> hand(result, file, name) { Intent(Intent.ACTION_VIEW).setDataAndType(it, mime) }
            "share" -> hand(result, file, name) {
                Intent.createChooser(Intent(Intent.ACTION_SEND).setType(mime).putExtra(Intent.EXTRA_STREAM, it)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION).apply { clipData = ClipData.newRawUri(name, it) }, null)
            }
            "save" -> if (Build.VERSION.SDK_INT >= 29 || canWrite()) save(file, name, mime, result) else ask { granted ->
                if (granted) save(file, name, mime, result) else result.error("permission", null, null)
            }
            else -> result.notImplemented()
        }
    }

    // ---- 打開、分享 ----

    private fun hand(result: MethodChannel.Result, file: File, name: String, intent: (Uri) -> Intent) {
        scope.launch {
            try {
                // 內部檔名是雜湊，別的 App 要看到真的檔名才開得對。
                val copy = withContext(Dispatchers.IO) { copyForOpen(file, openDir(), name) }
                val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", copy)
                val launch = intent(uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                if (launch.clipData == null) launch.clipData = ClipData.newRawUri(name, uri)
                val host = activity?.activity
                if (host == null) launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                (host ?: context).startActivity(launch)
                result.success(null)
            } catch (_: ActivityNotFoundException) {
                result.error("no_app", null, null)
            } catch (error: Exception) {
                result.error("failed", error.javaClass.simpleName, null)
            }
        }
    }

    private fun openDir() = File(context.cacheDir, "open")

    // ---- 存到手機 ----

    private fun save(file: File, name: String, mime: String, result: MethodChannel.Result) {
        scope.launch {
            try {
                result.success(withContext(Dispatchers.IO) {
                    if (Build.VERSION.SDK_INT >= 29) saveToMediaStore(file, name, mime) else saveToPublic(file, name, mime)
                })
            } catch (_: SecurityException) {
                result.error("permission", null, null)
            } catch (error: Exception) {
                result.error("failed", error.javaClass.simpleName, null)
            }
        }
    }

    private fun folder(mime: String) =
        if (mime.startsWith("image/")) Environment.DIRECTORY_PICTURES else Environment.DIRECTORY_DOWNLOADS

    /** 相簿和 Download 裡放TA傳的檔的資料夾，照配對來的名字。 */
    private fun hers() = safeName(XlNotification.Character.load(context).name).trim('.', ' ').ifEmpty { context.getString(R.string.app_name) }

    private fun saveToPublic(file: File, name: String, mime: String): String {
        val dir = File(Environment.getExternalStoragePublicDirectory(folder(mime)), hers()).apply { mkdirs() }
        val target = file.inputStream().use { LegacyDownloads.copy(it, dir, name) }
        MediaScannerConnection.scanFile(context, arrayOf(target.absolutePath), arrayOf(mime), null)
        return "${folder(mime)}/${hers()}/${target.name}"
    }

    @androidx.annotation.RequiresApi(29)
    private fun saveToMediaStore(file: File, name: String, mime: String): String {
        val resolver = context.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, name)
            put(MediaStore.MediaColumns.MIME_TYPE, mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, "${folder(mime)}/${hers()}")
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val volume = MediaStore.VOLUME_EXTERNAL_PRIMARY
        val uri = resolver.insert(if (mime.startsWith("image/")) MediaStore.Images.Media.getContentUri(volume)
            else MediaStore.Downloads.getContentUri(volume), values) ?: throw IOException("MediaStore refused the file")
        try {
            resolver.openOutputStream(uri)?.use { out -> file.inputStream().use { it.copyTo(out) } }
                ?: throw IOException("cannot write $uri")
            if (resolver.update(uri, ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }, null, null) <= 0) {
                throw IOException("cannot publish file")
            }
        } catch (error: Exception) {
            resolver.delete(uri, null, null)
            throw error
        }
        // 同名的系統會自己加 (1)，講它最後用的名字。
        val shown = resolver.query(uri, arrayOf(MediaStore.MediaColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        } ?: name
        return "${folder(mime)}/${hers()}/$shown"
    }

    /** Android 8、9 才需要問。 */
    private fun canWrite() =
        context.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED

    private fun ask(then: (Boolean) -> Unit) {
        val host = activity?.activity
        if (host == null || asked != null) return then(false)
        asked = then
        host.requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), PERMISSION)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray): Boolean {
        if (requestCode != PERMISSION) return false
        answered(grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED })
        return true
    }

    private fun answered(granted: Boolean) {
        val then = asked
        asked = null
        then?.invoke(granted)
    }

    // ---- 畫面 ----

    override fun onAttachedToActivity(binding: ActivityPluginBinding) {
        activity = binding
        binding.addRequestPermissionsResultListener(this)
    }

    override fun onReattachedToActivityForConfigChanges(binding: ActivityPluginBinding) = onAttachedToActivity(binding)

    override fun onDetachedFromActivityForConfigChanges() {
        activity?.removeRequestPermissionsResultListener(this)
        activity = null
    }

    override fun onDetachedFromActivity() {
        onDetachedFromActivityForConfigChanges()
        answered(false)
    }

    companion object {
        private const val PERMISSION = 0x5846
        private const val OPEN_HOURS = 24L

        /** 電腦給的類型；沒給或太籠統就照副檔名猜。 */
        fun mimeOf(given: String?, name: String): String {
            if (!given.isNullOrBlank() && given != "application/octet-stream") return given
            return MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase())
                ?: "application/octet-stream"
        }

        fun safeName(name: String): String =
            name.substringAfterLast('/').replace(Regex("[\\u0000-\\u001f\\\\:*?\"<>|]"), "_").trim().ifEmpty { "file" }

        /** 每個來源一個固定的副本：後面的檔不會換掉前面已經交出去的網址。 */
        internal fun copyForOpen(file: File, root: File, name: String): File {
            val target = File(File(root, file.name), name)
            val directory = target.parentFile!!.apply { mkdirs() }
            val temporary = File.createTempFile(".open-", ".part", directory)
            try {
                file.copyTo(temporary, overwrite = true)
                Files.move(temporary.toPath(), target.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
                return target
            } finally {
                temporary.delete()
            }
        }

        /** 交出去的副本留一天，別的 App 還來得及讀。 */
        internal fun tidy(dir: File) {
            val old = System.currentTimeMillis() - OPEN_HOURS * 3600 * 1000
            dir.listFiles()?.forEach { if (it.lastModified() < old) it.deleteRecursively() }
        }
    }
}
