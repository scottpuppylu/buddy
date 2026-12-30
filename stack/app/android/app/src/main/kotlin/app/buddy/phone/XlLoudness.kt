// 音量換成嘴巴開多大的算法搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/companion/companion_voice_source.dart（companionLoudness）
// commit da15c4d81。改動：它只讀 WAV，這裡用 Android 自己的解碼器，TA的語音是什麼格式都能算。
package app.buddy.phone

import android.media.AudioFormat
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.pow
import kotlin.math.sqrt

/** 一段語音每 [FRAME_MS] 毫秒多大聲，0 到 1，給舞台上的TA對嘴。只在手機上算，不傳出去。 */
object XlLoudness {
    const val FRAME_MS = 40
    /** 再長就只算前面這麼多格（10 分鐘）。 */
    private const val MOST = 15_000

    /** 解不開就是 null，TA就不對嘴，聲音照放。 */
    fun of(path: String): DoubleArray? {
        val extractor = MediaExtractor()
        var codec: MediaCodec? = null
        return try {
            extractor.setDataSource(path)
            val track = (0 until extractor.trackCount).firstOrNull {
                extractor.getTrackFormat(it).getString(MediaFormat.KEY_MIME)?.startsWith("audio/") == true
            } ?: return null
            extractor.selectTrack(track)
            val format = extractor.getTrackFormat(track)
            codec = MediaCodec.createDecoderByType(format.getString(MediaFormat.KEY_MIME)!!)
            codec.configure(format, null, null, 0)
            codec.start()
            decode(extractor, codec, Meter(format.getInteger(MediaFormat.KEY_SAMPLE_RATE), format.getInteger(MediaFormat.KEY_CHANNEL_COUNT)))
        } catch (_: Exception) {
            null
        } finally {
            runCatching { codec?.release() }
            extractor.release()
        }
    }

    private fun decode(extractor: MediaExtractor, codec: MediaCodec, first: Meter): DoubleArray? {
        var meter = first
        var float = false
        var fed = false
        var idle = 0
        val info = MediaCodec.BufferInfo()
        while (meter.count < MOST && idle < 200) {
            if (!fed) {
                val at = codec.dequeueInputBuffer(5_000)
                if (at >= 0) {
                    val size = extractor.readSampleData(codec.getInputBuffer(at)!!, 0)
                    if (size < 0) {
                        codec.queueInputBuffer(at, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                        fed = true
                    } else {
                        codec.queueInputBuffer(at, 0, size, extractor.sampleTime, 0)
                        extractor.advance()
                    }
                }
            }
            when (val at = codec.dequeueOutputBuffer(info, 5_000)) {
                MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                    val out = codec.outputFormat
                    // 有的解碼器會換取樣率；還沒開始算才換。
                    if (meter.count == 0) meter = Meter(out.getInteger(MediaFormat.KEY_SAMPLE_RATE), out.getInteger(MediaFormat.KEY_CHANNEL_COUNT))
                    float = out.containsKey(MediaFormat.KEY_PCM_ENCODING) &&
                        out.getInteger(MediaFormat.KEY_PCM_ENCODING) == AudioFormat.ENCODING_PCM_FLOAT
                }
                in 0..Int.MAX_VALUE -> {
                    idle = 0
                    val pcm = codec.getOutputBuffer(at)!!
                    pcm.position(info.offset).limit(info.offset + info.size)
                    meter.add(pcm, float)
                    codec.releaseOutputBuffer(at, false)
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) break
                }
                else -> idle++
            }
        }
        return meter.levels()
    }

    /** 收 PCM，算每一格多大聲。 */
    class Meter(rate: Int, private val channels: Int) {
        private val frame = maxOf(1, rate * FRAME_MS / 1000) * maxOf(1, channels)
        private val rms = ArrayList<Double>()
        private var sum = 0.0
        private var samples = 0
        val count get() = rms.size

        fun add(pcm: ByteBuffer, float: Boolean = false) {
            pcm.order(ByteOrder.nativeOrder())
            while (pcm.remaining() >= if (float) 4 else 2) {
                val sample = if (float) pcm.float.toDouble() else pcm.short / 32768.0
                sum += sample * sample
                if (++samples == frame) close()
            }
        }

        private fun close() {
            rms.add(sqrt(sum / samples))
            sum = 0.0
            samples = 0
        }

        /** 和自己最大聲的地方比。很小聲（換氣）嘴閉著，說話才開，也不會張到底。 */
        fun levels(): DoubleArray? {
            if (samples > 0) close()
            if (rms.isEmpty()) return null
            val peak = rms.max()
            return DoubleArray(rms.size) {
                val part = if (peak < 1e-4) 0.0 else rms[it] / peak
                if (part < 0.12) 0.0 else part.pow(0.7) * 0.9
            }
        }
    }
}
