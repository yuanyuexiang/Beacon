package com.beacon.executor

/** The phone uses the current identity, never a legacy binding or an address from the web. */
internal class ThunderbirdDraft(
  protocol: Int, engine: String, action: String, senderMode: String,
  val to: String, val subject: String, val body: String
) {
  init {
    require(protocol == PROTOCOL && engine == "thunderbird-app-v1" && action == "send_email" && senderMode == "current_app") {
      "这封邮件的确认方式已过期，请回网页重新预览并确认"
    }
    require(validAddress(to)) { "请在网页核对唯一收件邮箱" }
    require(subject.isNotBlank() && subject.codePointCount(0, subject.length) <= 200 &&
      subject.none { it in "\r\n\u0000" } && body.isNotBlank() && '\u0000' !in body) {
      "请在网页核对邮件主题和正文"
    }
  }

  fun matches(fields: ThunderbirdFields): Boolean {
    val recipient = singleRecipient(fields.to) ?: return false
    return recipient.equals(to, ignoreCase = true) && validAddress(fields.identity) &&
      fields.cc?.isBlank() == true && fields.bcc?.isBlank() == true && !fields.extras &&
      fields.subject == subject && fields.body.replace("\r\n", "\n") == body.replace("\r\n", "\n")
  }

  companion object {
    const val PROTOCOL = 8
    const val CHANNEL = "thunderbird"
    const val SENT = "thunderbird_sent_confirmed"
    const val NOT_CLICKED = "thunderbird_not_clicked"
    private val address = Regex("[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+")
    private fun validAddress(value: String) = value.length <= 254 && address.matches(value) &&
      ".." !in value && !value.startsWith('.') && ".@" !in value

    // Thunderbird's RecipientSelectView uses a comma-terminated token. Match the
    // entire field, never search a list or an incomplete "+N" summary for an address.
    fun singleRecipient(value: String): String? {
      val token = value.trim(' ').removeSuffix(",").trimEnd(' ')
      if (validAddress(token)) return token
      val open = token.indexOf('<')
      if (open < 0 || !token.endsWith('>')) return null
      val name = token.substring(0, open)
      if (name.any { it in "@,;>\r\n" } || '+' in name) return null
      return token.substring(open + 1, token.lastIndex).takeIf(::validAddress)
    }
  }
}

internal data class ThunderbirdFields(
  val identity: String, val to: String, val cc: String?, val bcc: String?,
  val subject: String, val body: String, val extras: Boolean
)

internal object PhoneMail {
  fun isMail(channel: String?) = channel == ThunderbirdDraft.CHANNEL || channel == "gmail"
  // Old uploads survive the upgrade but old authorizations are never replayed.
  fun needsReview(phase: String, error: Throwable? = null) = when (phase) {
    "preflight" -> error !is DeviceHttpError || error.code != 409
    "gmail_handoff", "click_attempted" -> true
    else -> error is SendUncertain
  }
}

/** Finishing the activity only queues the message. Only an explicit, fresh
 * success status for the current attempt can confirm the send. */
internal class ThunderbirdReceipt(private val started: Long, val clickedAt: Long = System.currentTimeMillis()) {
  private var positive = false
  private var contradicted = false
  private var queued = false
  fun observe(time: Long, message: String) {
    if (time < started || time - started > WAIT_MS) return
    when (message.trim().trimEnd('.', '。').lowercase()) {
      "message sent", "email sent", "邮件已发送", "邮件已发出" -> positive = true
      "queued", "queued for sending", "已加入发送队列", "queued in outbox", "已加入队列", "已加入发件箱", "已排队" -> queued = true
      "undoing", "undone", "sending cancelled", "message not sent",
      "couldn't send", "failed to send", "未发送", "发送失败", "已撤消", "已撤销", "已取消发送",
      "正在撤消", "正在撤销" -> contradicted = true
    }
  }
  fun mayInspect(now: Long, composerClosed: Boolean, undoVisible: Boolean) =
    now - started >= WAIT_MS && !contradicted && composerClosed && !undoVisible
  fun confirmed(now: Long, composerClosed: Boolean, undoVisible: Boolean) =
    mayInspect(now, composerClosed, undoVisible) && positive && !queued
  companion object { const val WAIT_MS = 8000L }
}
