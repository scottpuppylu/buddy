// The device report follows DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/islands/IslandsPlugin.kt
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only memory and battery saver; adds the room's own preferences, picking a backdrop photo and the widget.
package app.buddy.phone

import android.app.Activity
import android.app.ActivityManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.MediaStore
import io.flutter.embedding.engine.plugins.FlutterPlugin
import io.flutter.embedding.engine.plugins.activity.ActivityAware
import io.flutter.embedding.engine.plugins.activity.ActivityPluginBinding
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import io.flutter.plugin.common.PluginRegistry
import java.io.File
import kotlin.concurrent.thread

/** 房間要的手機能力。參數和回傳見 lib/room/room_prefs.dart。 */
class XlRoomPlugin : FlutterPlugin, ActivityAware, MethodChannel.MethodCallHandler,
    PluginRegistry.ActivityResultListener, PluginRegistry.NewIntentListener {
    private lateinit var context: Context
    private lateinit var methods: MethodChannel
    private val main = Handler(Looper.getMainLooper())
    private var activity: ActivityPluginBinding? = null
    private var picking: MethodChannel.Result? = null
    private val power get() = context.getSystemService(PowerManager::class.java)
    private val prefs get() = context.getSharedPreferences("room", Context.MODE_PRIVATE)
    private val folder get() = File(context.filesDir, "companion")

    private val saver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = methods.invokeMethod("saver", power.isPowerSaveMode)
    }

    override fun onAttachedToEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        context = binding.applicationContext
        methods = MethodChannel(binding.binaryMessenger, "app.buddy.phone/room")
        methods.setMethodCallHandler(this)
        val filter = IntentFilter(PowerManager.ACTION_POWER_SAVE_MODE_CHANGED)
        // 只收系統發的。
        if (Build.VERSION.SDK_INT >= 33) context.registerReceiver(saver, filter, Context.RECEIVER_NOT_EXPORTED)
        else context.registerReceiver(saver, filter)
    }

    override fun onDetachedFromEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        context.unregisterReceiver(saver)
        methods.setMethodCallHandler(null)
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "load" -> {
                val manager = context.getSystemService(ActivityManager::class.java)
                val memory = ActivityManager.MemoryInfo().also(manager::getMemoryInfo)
                result.success(mapOf("prefs" to prefs.getString("prefs", null), "totalMem" to memory.totalMem,
                    "lowRam" to manager.isLowRamDevice, "saver" to power.isPowerSaveMode,
                    "room" to (activity?.activity?.intent?.action == ROOM)))
            }
            "save" -> { prefs.edit().putString("prefs", call.arguments as String).apply(); result.success(null) }
            "pickImage" -> pick(result)
            "dropImage" -> { drop(call.arguments as String); result.success(null) }
            "keepImage" -> keep(call.arguments as ByteArray, result)
            "widget" -> { XlRoomWidget.refresh(context); result.success(null) }
            "screenOn" -> result.success(power.isInteractive)
            else -> result.notImplemented()
        }
    }

    /** 只刪自己複製進來的背景照。 */
    private fun drop(path: String) {
        val file = File(path)
        if (file.parentFile == folder && file.name.startsWith("backdrop_")) file.delete()
    }

    /** App 自己畫的圖（房間轉到的那一面），和背景照放同一個資料夾。 */
    private fun keep(bytes: ByteArray, result: MethodChannel.Result) {
        folder.mkdirs()
        thread {
            val path = runCatching { File.createTempFile("backdrop_island_", ".webp", folder).apply { writeBytes(bytes) }.path }.getOrNull()
            main.post { if (path == null) result.error("keep", "沒存成", null) else result.success(path) }
        }
    }

    private fun pick(result: MethodChannel.Result) {
        val activity = activity?.activity
        if (activity == null || picking != null) return result.success(null)
        picking = result
        val intent = if (Build.VERSION.SDK_INT >= 33) Intent(MediaStore.ACTION_PICK_IMAGES).setType("image/*")
            else Intent(Intent.ACTION_GET_CONTENT).setType("image/*").addCategory(Intent.CATEGORY_OPENABLE)
        try {
            activity.startActivityForResult(intent, PICK)
        } catch (_: Exception) {
            picking = null
            result.error("pick", "這支手機沒有可以選照片的畫面", null)
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?): Boolean {
        if (requestCode != PICK) return false
        val result = picking ?: return true
        picking = null
        val from = data?.data
        if (resultCode != Activity.RESULT_OK || from == null) { result.success(null); return true }
        thread {
            val path = runCatching { copy(from) }.getOrNull()
            main.post { if (path == null) result.error("pick", "這張照片讀不出來或太大", null) else result.success(path) }
        }
        return true
    }

    /** 複製進 App 自己的資料夾，相簿那張之後刪掉也還在。 */
    private fun copy(from: Uri): String? {
        folder.mkdirs()
        val to = File(folder, "backdrop_${System.currentTimeMillis()}")
        var size = 0L
        val whole = context.contentResolver.openInputStream(from)?.use { input ->
            to.outputStream().use { output ->
                val buffer = ByteArray(64 * 1024)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    size += n
                    if (size > MAX_BYTES) return@use false
                    output.write(buffer, 0, n)
                }
                true
            }
        } ?: false
        if (whole && size > 0) return to.path
        to.delete()
        return null
    }

    override fun onNewIntent(intent: Intent): Boolean {
        if (intent.action != ROOM) return false
        methods.invokeMethod("room", null)
        return true
    }

    override fun onAttachedToActivity(binding: ActivityPluginBinding) {
        activity = binding
        binding.addActivityResultListener(this)
        binding.addOnNewIntentListener(this)
    }

    override fun onDetachedFromActivity() {
        activity?.removeActivityResultListener(this)
        activity?.removeOnNewIntentListener(this)
        activity = null
        picking?.success(null)
        picking = null
    }

    override fun onReattachedToActivityForConfigChanges(binding: ActivityPluginBinding) = onAttachedToActivity(binding)
    override fun onDetachedFromActivityForConfigChanges() = onDetachedFromActivity()

    companion object {
        /** 小工具點了進房間。 */
        const val ROOM = "app.buddy.phone.ROOM"
        private const val PICK = 7304
        private const val MAX_BYTES = 32L * 1024 * 1024
    }
}
