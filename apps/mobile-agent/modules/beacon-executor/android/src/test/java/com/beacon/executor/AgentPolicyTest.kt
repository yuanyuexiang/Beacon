package com.beacon.executor

import org.junit.Assert.*
import org.junit.Test

class AgentPolicyTest {
  @Test fun whatsappPlaceholderIsNotAnotherDraft() {
    assertTrue(AgentPolicy.emptyComposer("发消息", null, false, "com.whatsapp", "com.whatsapp:id/entry"))
    assertTrue(AgentPolicy.emptyComposer("Message", null, false, "com.whatsapp.w4b", "com.whatsapp.w4b:id/entry"))
    assertFalse(AgentPolicy.emptyComposer("客户草稿", null, false, "com.whatsapp", "com.whatsapp:id/entry"))
    assertFalse(AgentPolicy.emptyComposer("发消息", null, false, "other.app", "other.app:id/entry"))
    assertFalse(AgentPolicy.emptyComposer("Message", null, false, "com.whatsapp", "com.whatsapp:id/search"))
    assertTrue(AgentPolicy.emptyComposer("提示", "提示", false, "other.app", "field"))
  }
  @Test fun sendCannotBeReplayed() {
    for (a in listOf("tap", "input", "send", "scroll", "back", "alternate")) assertFalse(AgentPolicy.allowed(a, true))
    assertTrue(AgentPolicy.allowed("wait", true))
    assertTrue(AgentPolicy.allowed("send", false))
  }
  @Test fun noClickIsNotSuccessAndUnknownIsPreserved() {
    assertEquals("unknown", AgentPolicy.terminal("sent", false, true))
    assertEquals("unknown", AgentPolicy.terminal("sent", true, false))
    assertEquals("sent", AgentPolicy.terminal("sent", true, true))
    assertEquals("unknown", AgentPolicy.terminal("failed", true, false))
    assertEquals("unavailable", AgentPolicy.terminal("unavailable", false, false))
  }
  @Test fun publicEntryDoesNotAuthorizePostOrExistingDraftSend() {
    assertFalse(AgentPolicy.blocked("评论", true))
    assertTrue(AgentPolicy.blocked("发布", true))
    assertTrue(AgentPolicy.draftSendControl("发送消息", true))
    assertFalse(AgentPolicy.draftSendControl("发送消息", false))
  }
  @Test fun destructiveControlsAreNotNavigation() {
    assertTrue(AgentPolicy.blocked("Send"))
    assertTrue(AgentPolicy.blocked("删除"))
    assertFalse(AgentPolicy.blocked("Message"))
  }
  @Test fun actionVariantsAreBlockedOnTheClickedAncestor() {
    // Labels of the node Android actually clicks: the model may pick an icon or a child text.
    for (labels in listOf(
      listOf("Voice call"), listOf("Audio call, button"), listOf("", "视频通话"), listOf("Follow back"),
      listOf("Profile photo", "Invite Jane to connect"), listOf("Quick reply", "Opening hours?"),
      listOf("常见问题", "营业时间？"), listOf("Jane Doe", "Like"), listOf("赞"), listOf("加好友"),
      listOf("Send a like"), listOf("Send message request"), listOf("Get started")
    )) assertFalse(labels.toString(), AgentPolicy.tapAllowed(labels, false, false, false))
  }
  @Test fun chipsInsideAConversationCannotBeTapped() {
    // A FAQ or quick-reply chip's own text is just a question or a short answer.
    for (labels in listOf(listOf("What are your opening hours?"), listOf("Yes"), listOf("Message"), emptyList<String>()))
      assertFalse(labels.toString(), AgentPolicy.tapAllowed(labels, false, false, true))
    assertTrue(AgentPolicy.tapAllowed(listOf("Not now"), false, false, true))
    assertTrue(AgentPolicy.tapAllowed(listOf("以后再说"), false, false, true))
    assertFalse(AgentPolicy.tapAllowed(listOf("Not now", "Voice call"), false, false, true))
  }
  @Test fun navigationTargetsRemainTappable() {
    for (label in listOf("Message", "Messages", "Send message", "发消息", "发送消息", "私信", "Chat", "Open in Messenger",
        "Search", "搜索", "Back", "返回", "More", "Posts", "About", "Videos", "视频", "Reels", "Calloway Bar & Grill"))
      assertTrue(label, AgentPolicy.tapAllowed(listOf(label), false, false, false))
    assertTrue(AgentPolicy.tapAllowed(emptyList(), false, false, false))
    assertTrue(AgentPolicy.tapAllowed(listOf("12 comments"), true, false, false))
    assertFalse(AgentPolicy.tapAllowed(listOf("12 comments"), false, false, false))
    assertFalse(AgentPolicy.tapAllowed(listOf("Send message"), false, true, false))
  }
}
