package com.beacon.executor

import com.beacon.executor.ThunderbirdReceipt.Surface

/** The origin is held only until this operation ends. It is never journaled or uploaded. */
internal data class MailWindow(val id: Int, val previous: Int?, val previousApp: String?) {
  fun surface(
    current: Int?, app: String?, beacon: String, composer: Boolean, originalPresent: Boolean, activeApp: Boolean
  ): Surface = when {
    current == null || app == null -> Surface.TRANSITION
    current == id && composer -> Surface.COMPOSE
    current == id -> Surface.TRANSITION
    composer -> Surface.INTERRUPTED
    app != previousApp && app != beacon -> Surface.INTERRUPTED
    originalPresent || !activeApp -> Surface.TRANSITION
    current == previous || app == beacon -> Surface.RETURNED
    else -> Surface.TRANSITION
  }
}

/** A successful accessibility action plus a normal return from this exact compose window
 * confirms submission to the app only. We never inspect a mailbox or infer delivery. */
internal enum class MailOutcome(val status: String, val code: String, val detail: String) {
  SUBMITTED("submitted", "thunderbird_submitted", "已提交发送。Thunderbird 写信窗口已关闭，未观察到错误提示。"),
  FAILED("failed", "thunderbird_send_failed", "Thunderbird 已提示发送失败，请检查手机。"),
  OPEN("unknown", "thunderbird_compose_open", "写信窗口仍未关闭。请检查 Thunderbird，切勿重发。"),
  INTERRUPTED("unknown", "thunderbird_interrupted", "发送操作中断或无法确认窗口正常关闭。请核对 Thunderbird，切勿重发。")
}

internal class ThunderbirdReceipt(private val started: Long, val window: Int) {
  private var accepted = false
  private var failed = false
  private var interrupted = false
  private var closedAt: Long? = null

  // Called only after performAction(ACTION_CLICK) returned true on the verified send button.
  fun clickAccepted() { accepted = true }

  fun observe(time: Long, message: String) {
    if (time < started) return
    val text = message.trim().trimEnd('.', '。').lowercase()
    when {
      failures.any { text == it || text.startsWith("$it:") || text.startsWith("$it：") } -> failed = true
      text in cancellations -> interrupted = true
    }
  }

  fun otherAction(time: Long) {
    if (time >= started) interrupted = true
  }

  enum class Surface { COMPOSE, TRANSITION, RETURNED, INTERRUPTED }

  // Require two stable observations spanning the dismissal animation. An invisible or
  // replaced root, a lock screen or a different app alone are never a successful close.
  fun result(now: Long, surface: Surface, undoVisible: Boolean = false): MailOutcome? {
    if (failed) return MailOutcome.FAILED
    if (!accepted || interrupted || now < started || surface == Surface.INTERRUPTED) return MailOutcome.INTERRUPTED
    if (surface == Surface.RETURNED && !undoVisible) {
      val since = closedAt
      if (since == null) closedAt = now
      else if (now - since >= STABLE_MS && now - started <= TIMEOUT_MS + POLL_MS) return MailOutcome.SUBMITTED
    } else {
      closedAt = null
    }
    if (now - started < TIMEOUT_MS) return null
    return if (surface == Surface.COMPOSE) MailOutcome.OPEN else MailOutcome.INTERRUPTED
  }

  companion object {
    const val POLL_MS = 150L
    const val STABLE_MS = 600L
    const val TIMEOUT_MS = 3500L
    private val failures = setOf("failed to send", "failed to send message", "message not sent", "couldn't send",
      "couldn't send message", "error sending message", "sending failed", "unable to send message",
      "未发送", "发送失败", "邮件发送失败", "无法发送邮件", "发送邮件失败", "发送邮件时出错")
    private val cancellations = setOf("undoing", "undone", "sending cancelled", "sending canceled",
      "已撤消", "已撤销", "已取消发送", "正在撤消", "正在撤销", "draft saved", "draft discarded", "已保存草稿", "已舍弃草稿")
  }
}
