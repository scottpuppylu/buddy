package app.buddy.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.PI
import kotlin.math.sin

class LoudnessTest {
    /** [parts]：每段 (幾毫秒, 多大聲)，兩聲道。 */
    private fun tone(vararg parts: Pair<Int, Double>): ByteBuffer {
        val rate = 24_000
        val all = parts.flatMap { (ms, loud) -> (0 until rate * ms / 1000).map { (sin(2 * PI * 220 * it / rate) * loud * 32000).toInt().toShort() } }
        return ByteBuffer.allocate(all.size * 4).order(ByteOrder.nativeOrder()).apply { all.forEach { putShort(it); putShort(it) } }.also { it.flip() }
    }

    @Test fun `loud opens the mouth, a breath keeps it shut, never all the way`() {
        val meter = XlLoudness.Meter(24_000, 2)
        meter.add(tone(400 to 1.0, 400 to 0.05, 420 to 0.5))
        val levels = meter.levels()!!
        assertEquals("最後不滿一格的也算", 31, levels.size)
        assertEquals(0.9, levels[4], 0.02)
        assertEquals(0.0, levels[14], 0.0)
        assertTrue(levels[24] in 0.45..0.65)
        assertTrue(levels.all { it in 0.0..0.9 })
    }

    @Test fun `silence is a shut mouth and nothing at all is no answer`() {
        assertTrue(XlLoudness.Meter(24_000, 2).apply { add(tone(200 to 0.0)) }.levels()!!.all { it == 0.0 })
        assertNull(XlLoudness.Meter(24_000, 2).levels())
    }
}
