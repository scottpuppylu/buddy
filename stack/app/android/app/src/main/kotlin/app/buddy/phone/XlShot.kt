package app.buddy.phone

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.DisplayMetrics
import android.util.Log
import android.view.WindowManager
import app.buddy.phone.pet.XlFloat
import java.io.File
import java.io.IOException

/** 「截圖問」：截現在這一個畫面。每次都由系統問他要不要給，只拍一張就關掉。 */
object XlShot {
    private const val TAG = "XlShot"

    /** 系統的詢問退場後才拍。 */
    private const val SETTLE_MS = 700L
    private const val GIVE_UP_MS = 4_000L

    /** 開系統的詢問。開不了回 false。 */
    fun start(context: Context): Boolean = try {
        context.startActivity(Intent(context, XlShotActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_ANIMATION))
        true
    } catch (error: Exception) {
        Log.w(TAG, "consent not shown: ${error.javaClass.simpleName}")
        false
    }

    /** [grant] 是系統給的同意。拍好（或拍不到，null）回到主執行緒的 [done]，只回一次。 */
    fun take(context: Context, code: Int, grant: Intent, done: (File?) -> Unit) {
        val main = Handler(Looper.getMainLooper())
        val projection: MediaProjection = context.getSystemService(MediaProjectionManager::class.java).getMediaProjection(code, grant)
            ?: return done(null)
        val dm = DisplayMetrics()
        if (Build.VERSION.SDK_INT >= 30) {
            val bounds = context.getSystemService(WindowManager::class.java).maximumWindowMetrics.bounds
            dm.setTo(context.resources.displayMetrics)
            dm.widthPixels = bounds.width()
            dm.heightPixels = bounds.height()
        } else @Suppress("DEPRECATION") context.getSystemService(WindowManager::class.java).defaultDisplay.getRealMetrics(dm)
        val reader = ImageReader.newInstance(dm.widthPixels, dm.heightPixels, PixelFormat.RGBA_8888, 2)
        var display: VirtualDisplay? = null
        var over = false
        fun finish(bitmap: Bitmap?) {
            if (over) return
            over = true
            main.removeCallbacksAndMessages(null)
            display?.release()
            reader.close()
            projection.stop()
            done(bitmap?.let { save(context, it) })
        }
        projection.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() = finish(null)
        }, main)
        fun snap() {
            if (over) return
            val image = reader.acquireLatestImage() ?: return
            val plane = image.planes[0]
            val wide = plane.rowStride / plane.pixelStride
            val bitmap = Bitmap.createBitmap(wide, image.height, Bitmap.Config.ARGB_8888).apply { copyPixelsFromBuffer(plane.buffer) }
            image.close()
            finish(if (wide == dm.widthPixels) bitmap else Bitmap.createBitmap(bitmap, 0, 0, dm.widthPixels, dm.heightPixels))
        }
        try {
            // 先不收，等詢問的畫面退掉；之後沒有新的一格就用最後那一格。
            display = projection.createVirtualDisplay("shot", dm.widthPixels, dm.heightPixels, dm.densityDpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, reader.surface, null, main)
        } catch (error: Exception) {
            Log.w(TAG, "no display: ${error.javaClass.simpleName}")
            return finish(null)
        }
        main.postDelayed({
            snap()
            if (!over) reader.setOnImageAvailableListener({ snap() }, main)
        }, SETTLE_MS)
        main.postDelayed({ finish(null) }, GIVE_UP_MS)
    }

    /** 存成要一起傳的圖。 */
    fun save(context: Context, bitmap: Bitmap): File? = try {
        File(context.cacheDir, "shot.jpg").also { file ->
            file.outputStream().use { bitmap.compress(Bitmap.CompressFormat.JPEG, 90, it) }
        }
    } catch (_: IOException) { null } finally { bitmap.recycle() }
}

/** 只負責叫出系統的詢問，自己看不見。 */
class XlShotActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (savedInstanceState != null) return
        val manager = getSystemService(MediaProjectionManager::class.java)
        // 只問「整個畫面」：截單一個 App 會先把他帶離現在看的地方。
        startActivityForResult(if (Build.VERSION.SDK_INT >= 34) manager.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
            else manager.createScreenCaptureIntent(), 1)
    }

    @Deprecated("沒有別的要用 androidx 的地方")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (resultCode == RESULT_OK && data != null) XlAlwaysOnService.shoot(this, resultCode, data)
        else XlFloat.get(this).captured(null)
        finish()
    }
}
