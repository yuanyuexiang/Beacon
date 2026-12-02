package com.beacon.executor

/** The model chooses controls; frozen text and one-send semantics remain device-owned. */
object AgentPolicy {
  fun emptyComposer(text: String?, hint: String?, showingHint: Boolean, pkg: String?, resource: String?): Boolean {
    if (text.isNullOrBlank() || showingHint || (!hint.isNullOrBlank() && text == hint)) return true
    // WhatsApp exposes its placeholder as text on some versions, without hint metadata.
    return pkg in setOf("com.whatsapp", "com.whatsapp.w4b") && resource == "$pkg:id/entry" &&
      text.trim() in setOf("发消息", "发送消息", "Message", "Type a message")
  }
  fun allowed(action: String, attempted: Boolean): Boolean = if (attempted) action in setOf("wait", "finish") else
    action in setOf("tap", "input", "send", "scroll", "back", "wait", "finish", "alternate")
  fun terminal(outcome: String, attempted: Boolean, observed: Boolean): String = when {
    attempted && outcome != "sent" -> "unknown"
    outcome == "sent" -> if (attempted && observed) "sent" else "unknown"
    outcome in setOf("unavailable", "needs_action", "failed") -> outcome
    else -> "needs_action"
  }
  fun draftSendControl(text: String, hasDraft: Boolean): Boolean = hasDraft &&
    Regex("(?i)send|post|publish|发送|发布").containsMatchIn(text)
  // Public-comment jobs may open the comment entry ("Comment", "12 comments"), never post it.
  private fun commentEntry(text: String) = NavigationPolicy.normalized(text).filterNot { it.isDigit() } in
    setOf("comment", "comments", "评论", "条评论", "回复", "reply", "replies")
  fun blocked(text: String, publicComment: Boolean = false) =
    NavigationPolicy.forbidden(text) && !(publicComment && commentEntry(text))
  private val dismissals = setOf(
    "close", "dismiss", "notnow", "later", "maybelater", "skip", "cancel", "gotit", "nothanks", "ok", "okay", "back", "navigateup",
    "关闭", "取消", "以后再说", "暂不", "稍后", "稍后再说", "跳过", "知道了", "我知道了", "好", "好的", "确定", "不用了", "返回", "向上导航"
  )
  /**
   * A model-chosen tap. [labels] are the own and descendant texts of the node Android will actually
   * click (the nearest clickable ancestor), not only the label the model picked. Inside an open
   * conversation a tap may only dismiss an overlay: FAQ/quick-reply chips there send text nobody
   * confirmed, and their own text is just a question. Input, send, back and scroll remain available.
   */
  fun tapAllowed(labels: List<String>, publicComment: Boolean, hasDraft: Boolean, conversation: Boolean): Boolean {
    val values = labels.map { it.trim() }.filter { it.isNotEmpty() }
    if (values.any { blocked(it, publicComment) || draftSendControl(it, hasDraft) }) return false
    return !conversation || (values.isNotEmpty() && values.all { NavigationPolicy.normalized(it) in dismissals })
  }
}
