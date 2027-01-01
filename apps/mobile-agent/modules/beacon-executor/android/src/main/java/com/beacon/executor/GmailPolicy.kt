package com.beacon.executor

/** A web confirmation authorises exactly one send from the current Gmail account. */
internal class GmailDraft(
  protocol: Int, engine: String, action: String, senderMode: String,
  val to: String, val subject: String, val body: String
) {
  init {
    require(protocol == 7 && engine == "gmail-app-v4" && action == "send_email" && senderMode == "current_app") {
      "这封邮件的确认方式已过期，请回网页重新预览并确认"
    }
    require(validAddress(to)) { "请在网页核对唯一收件邮箱" }
    require(subject.isNotBlank() && subject.codePointCount(0, subject.length) <= 200 &&
      subject.none { it in "\r\n\u0000" } && body.isNotBlank() && '\u0000' !in body) {
      "请在网页核对邮件主题和正文"
    }
  }

  // Gmail's external composer can expose a single trailing non-breaking space
  // as the caret placeholder. Never trim user whitespace or an extra signature.
  private fun sameBody(value: String): Boolean {
    val expected = body.replace("\r\n", "\n")
    val actual = value.replace("\r\n", "\n")
    return actual == expected || actual == expected + "\u00a0"
  }

  fun matches(fields: GmailFields) =
    fields.to.singleOrNull()?.equals(to, ignoreCase = true) == true &&
      fields.cc?.isEmpty() == true && fields.bcc?.isEmpty() == true && !fields.attachment &&
      fields.subject == subject && sameBody(fields.body)

  companion object {
    private val address = Regex("[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+")
    private fun validAddress(value: String) = value.length <= 254 && address.matches(value) &&
      ".." !in value && !value.startsWith('.') && ".@" !in value

    // A PeopleKit chip can show only a name while announcing the full address.
    fun chip(text: String, description: String): String? {
      val parts = description.split(',', '，').map { it.trim() }.filter { it.isNotEmpty() }
      val actual = parts.lastOrNull() ?: text
      if (!validAddress(actual) || ('@' in text && !text.equals(actual, true))) return null
      if (parts.dropLast(1).any { '@' in it && !it.equals(actual, true) }) return null
      return actual
    }

    const val SENT = "gmail_sent_confirmed"
    const val NOT_CLICKED = "gmail_not_clicked"
    // Existing journals from 1.0.9 can upload their result but can never be executed again.
    fun needsReview(phase: String, error: Throwable? = null) = when (phase) {
      "preflight" -> error !is DeviceHttpError || error.code != 409
      "gmail_handoff", "click_attempted" -> true
      else -> error is SendUncertain
    }
  }
}

internal data class GmailFields(
  val to: List<String>, val cc: List<String>?, val bcc: List<String>?,
  val subject: String, val body: String, val attachment: Boolean
)

/** Only short, explicit Gmail status messages from the time of this click. Never infer
 * success from the click, a closed composer, progress, or an outbox entry. */
internal class GmailReceipt(private val started: Long) {
  private var positive = false
  private var contradicted = false
  fun observe(time: Long, message: String) {
    if (time < started || time - started > WAIT_MS) return
    when (message.trim().trimEnd('.', '。').lowercase()) {
      "sent", "message sent", "email sent", "已发送", "邮件已发送", "已发出", "邮件已发出" -> positive = true
      "queued", "queued for sending", "已加入发送队列", "queued in outbox", "undoing", "undone", "sending cancelled", "message not sent",
      "couldn't send", "failed to send", "未发送", "发送失败", "已撤消", "已撤销", "已取消发送",
      "正在撤消", "正在撤销", "已加入队列", "已加入发件箱", "已排队" -> contradicted = true
    }
  }
  fun confirmed(now: Long, composerClosed: Boolean, undoVisible: Boolean) =
    now - started >= WAIT_MS && positive && !contradicted && composerClosed && !undoVisible
  companion object { const val WAIT_MS = 8000L }
}
