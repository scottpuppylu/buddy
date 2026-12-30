// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/pet/OverlayViews.kt
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: the bubble holds her own words and the buttons of that message; the button guard is this file's own.
package app.buddy.phone.pet

import app.buddy.phone.R
import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.SystemClock
import android.text.TextUtils
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView

/**
 * The bubble: what she says, up to [COMPANION_LINES] lines, the rest in her chat a tap away; under it
 * the buttons of that message ([setActions]).
 */
@SuppressLint("ViewConstructor")
internal class BubbleView(context: Context, onTap: () -> Unit) : LinearLayout(context) {
    private val palette = OverlayPalette.of(context)
    private val bg = BubbleBackground(
        palette,
        radius = context.dp(16f).toFloat(),
        tailW = context.dp(14f).toFloat(),
        tailH = context.dp(7f).toFloat(),
        strokeW = context.dp(1f).coerceAtLeast(1).toFloat(),
        shade = context.dp(SHADE_DP).toFloat(),
    )
    private val padH = context.dp(14f)
    private val padV = context.dp(10f)
    private val text = TextView(context).apply {
        textSize = 14.5f
        setTextColor(palette.ink)
        setLineSpacing(0f, 1.22f)
        maxLines = COMPANION_LINES
        ellipsize = TextUtils.TruncateAt.END
    }
    private val actions = LinearLayout(context).apply { orientation = VERTICAL; visibility = GONE }
    private var wide = false

    init {
        orientation = VERTICAL
        background = bg
        addView(text, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT))
        addView(actions, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = context.dp(8f) })
        isClickable = true
        setOnClickListener { onTap() }
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_YES
        accessibilityLiveRegion = ACCESSIBILITY_LIVE_REGION_POLITE
        setTail(0, Tail.DOWN)
    }

    val maxBubbleWidth: Int get() = context.dp(if (wide) 272f else 264f)

    /** How far the tail reaches out of the card. */
    val tailPx: Int get() = bg.tailH.toInt()

    /** The room round the card for its shadow, on every side: the window is this much larger. */
    val shadePx: Int get() = bg.shade.toInt()

    fun bind(line: String) {
        text.text = line
        contentDescription = line
    }

    /** After [measureCard]: her words show whole, nothing cut off at the last line. */
    fun textWhole(): Boolean {
        val layout = text.layout ?: return false
        return layout.lineCount <= text.maxLines && layout.getEllipsisCount(layout.lineCount - 1) == 0
    }

    private val buttons = ArrayList<TextView>()

    /** Puts [list] under her words. No touch before [armedAt] (the bubble may pop up under a finger), none through another window. */
    fun setActions(list: List<BubbleAction>, armedAt: Long, onAction: (BubbleAction) -> Unit) {
        actions.removeAllViews()
        buttons.clear()
        wide = list.isNotEmpty()
        actions.visibility = if (list.isEmpty()) GONE else VISIBLE
        val gap = context.dp(8f)
        for ((i, a) in list.withIndex()) {
            val primary = a.kind == BubbleAction.Kind.MAIN
            val open = a.kind == BubbleAction.Kind.OPEN
            val b = GuardedButton(context, armedAt).apply {
                text = a.label
                textSize = 14f
                typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
                gravity = Gravity.CENTER
                minHeight = context.dp(44f)
                setPadding(context.dp(12f), context.dp(6f), context.dp(12f), context.dp(6f))
                setTextColor(when {
                    primary -> palette.onAccent
                    open -> palette.onTonal
                    a.kind == BubbleAction.Kind.DANGER -> palette.danger
                    else -> palette.ink
                })
                background = GradientDrawable().apply {
                    cornerRadius = context.dp(12f).toFloat()
                    setColor(if (primary) palette.accent else if (open) palette.tonal else palette.fill)
                    if (!primary && !open) setStroke(context.dp(1f).coerceAtLeast(1), palette.stroke)
                }
                isClickable = true
                isFocusable = true
                setOnClickListener { onAction(a) }
            }
            buttons += b
            actions.addView(b, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { if (i > 0) topMargin = gap })
        }
        // Guarded answers read as off until they take touches, as on phone control's prompt.
        val wait = (armedAt - SystemClock.uptimeMillis()).coerceAtLeast(0)
        for (b in buttons) {
            if (wait == 0L) continue
            b.alpha = 0.5f
            b.animate().alpha(1f).setStartDelay(wait).setDuration(120).start()
        }
    }

    /** 按了一顆，等電腦回：都先不能再按。 */
    fun setBusy(on: Boolean) {
        for (b in buttons) {
            b.isEnabled = !on
            b.alpha = if (on) 0.5f else 1f
        }
    }

    /**
     * Points the tail [tail]wards, [at] px along that edge of the card; the card grows by [tailPx]
     * on that side, the window by [shadePx] more on every side.
     */
    fun setTail(at: Int, tail: Tail) {
        bg.tailAt = at.toFloat()
        bg.tail = tail
        val t = tailPx
        val s = shadePx
        setPadding(
            s + padH + (if (tail == Tail.LEFT) t else 0), s + padV + (if (tail == Tail.UP) t else 0),
            s + padH + (if (tail == Tail.RIGHT) t else 0), s + padV + (if (tail == Tail.DOWN) t else 0),
        )
        invalidate()
    }

    /** The card's size, the tail and the shadow left out, within [maxBubbleWidth] whichever side the tail is on. */
    fun measureCard(): Pair<Int, Int> {
        val tail = bg.tail ?: Tail.DOWN
        val side = tail == Tail.LEFT || tail == Tail.RIGHT
        val s = 2 * shadePx
        measure(
            MeasureSpec.makeMeasureSpec(maxBubbleWidth + s + if (side) tailPx else 0, MeasureSpec.AT_MOST),
            MeasureSpec.makeMeasureSpec(0, MeasureSpec.UNSPECIFIED),
        )
        return when (tail) {
            Tail.DOWN, Tail.UP -> measuredWidth - s to measuredHeight - s - tailPx
            Tail.LEFT, Tail.RIGHT -> measuredWidth - s - tailPx to measuredHeight - s
        }
    }

    companion object {
        /** The bubble's shadow falls this far round it. */
        const val SHADE_DP = 8f

        /** Her words: this many lines in the bubble, all of them in her chat. */
        const val COMPANION_LINES = 8

    }
}

/** A bubble's button: no touch before [armedAt], none through another app's window. */
@SuppressLint("ViewConstructor")
internal class GuardedButton(context: Context, private val armedAt: Long) : TextView(context) {
    private var rejected = false

    init {
        filterTouchesWhenObscured = true
    }

    override fun dispatchTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_DOWN) {
            rejected = !isEnabled || SystemClock.uptimeMillis() < armedAt ||
                event.flags and (MotionEvent.FLAG_WINDOW_IS_OBSCURED or MotionEvent.FLAG_WINDOW_IS_PARTIALLY_OBSCURED) != 0
        }
        if (rejected) {
            if (event.actionMasked == MotionEvent.ACTION_UP || event.actionMasked == MotionEvent.ACTION_CANCEL) isPressed = false
            return true
        }
        return super.dispatchTouchEvent(event)
    }

    override fun performClick(): Boolean {
        if (!isEnabled || SystemClock.uptimeMillis() < armedAt) return false
        return super.performClick()
    }

}

/** The 「×」 at the bottom middle while dragging; [setArmed] grows it when the pet is over it. */
internal class DismissTargetView(context: Context) : View(context) {
    private val palette = OverlayPalette.of(context)
    private val disc = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = palette.fill; style = Paint.Style.FILL }
    private val ring = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = palette.stroke; style = Paint.Style.STROKE; strokeWidth = context.dp(1f).coerceAtLeast(1).toFloat()
    }
    private val cross = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = palette.ink; style = Paint.Style.STROKE; strokeWidth = context.dp(2f).toFloat(); strokeCap = Paint.Cap.ROUND
    }
    var armed = false
        private set

    fun setArmed(on: Boolean) {
        if (on == armed) return
        armed = on
        animate().scaleX(if (on) 1.2f else 1f).scaleY(if (on) 1.2f else 1f).setDuration(120).start()
    }

    override fun onDraw(canvas: Canvas) {
        val c = width / 2f
        val r = c / 1.2f - ring.strokeWidth
        canvas.drawCircle(c, c, r, disc)
        canvas.drawCircle(c, c, r, ring)
        val a = r * 0.36f
        canvas.drawLine(c - a, c - a, c + a, c + a, cross)
        canvas.drawLine(c - a, c + a, c + a, c - a, cross)
    }
}
