package com.beacon.executor

/** Navigation has no send/type tool. Public replies and account-changing actions are excluded. */
object NavigationPolicy {
  fun normalized(value: String) = value.lowercase().replace(Regex("[^\\p{L}\\p{N}]"), "")
  fun sameTitle(actual: String, expected: String) = normalized(expected).length >= 4 && normalized(actual) == normalized(expected)
  fun title(text: String, expected: String, top: Int, bottom: Int, height: Int) =
    sameTitle(text, expected) && top >= 0 && bottom > top && bottom <= height * .22
  fun navigationLabel(value: String): String? = when (value.trim().lowercase()) {
    "message", "send message", "发消息", "发送消息", "私信", "messenger", "在 messenger 中打开", "open in messenger", "chat", "聊天" -> "open_messages"
    "more", "more options", "更多", "更多选项", "⋯", "…", "..." -> "open_more"
    else -> null
  }
  // Containment, not exact labels: "Voice call", "视频通话", "Follow back", "Invite … to connect" and
  // quick-reply/FAQ chips are actions. English words match from a word start, so names such as
  // "Calloway" and profile tabs such as "Posts" or "Videos" stay reachable.
  private val forbiddenWords = Regex(
    """(?i)\b(send|unsend|publish|comment|(un)?follow|connect|invit|inmail|subscrib|purchas|delet|remov|block|report|suggest)""" +
      """|\b(post(ed|ing)?|repl(y|ies|ied)|(un)?like[sd]?|react(ion|ions|ed)?|call(s|ed|ing)?|voice|video|audio|buy|pay(ment|ments)?|shar(e|ed|ing)|wave[sd]?|faqs?)\b""" +
      """|\badd(ed)?\s+(as\s+(a\s+)?)?friends?\b|\bfriend\s+request|\b(log|sign)\s*out\b|\bswitch\s+(account|profile)""" +
      """|\bquick[\s_-]*repl|\bsmart[\s_-]*repl|\bice[\s_-]*breaker|\bfrequently\s+asked|\bget\s+started\b|\bsay\s+(hi|hello)\b""" +
      """|发送|发布|发帖|评论|回复|关注|回关|赞|表情回应|建立联系|邀请|加好友|加为好友|添加好友|好友请求|通话|语音|视频通话|视频聊天|视频电话""" +
      """|电话|拨打|呼叫|订阅|购买|付款|支付|退出登录|切换账号|切换帐号|快捷回复|快速回复|推荐回复|建议|常见问题|打招呼|挥手|开始使用""" +
      """|分享|转发|删除|移除|屏蔽|拉黑|举报|撤回"""
  )
  // Exact entries such as "Send message"/"发送消息" only open the chat and stay allowed.
  fun forbidden(value: String): Boolean {
    val text = value.trim()
    return text.isNotEmpty() && navigationLabel(text) == null && forbiddenWords.containsMatchIn(text)
  }
  fun privateComposer(hint: String, resourceId: String, editable: Boolean): Boolean = editable &&
    !Regex("comment|search|reply_to").containsMatchIn(resourceId.lowercase()) &&
    hint.trim().lowercase() in setOf("message", "message…", "message...", "write a message", "write a message…", "write a message...", "type a message", "type a message…", "输入消息", "输入消息…", "输入消息...", "发消息", "发送消息")
  fun mayContinue(action: String) = action in setOf("open_messages", "open_more", "close_popup", "scroll", "back", "wait")
}
