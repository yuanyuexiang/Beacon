package com.beacon.executor

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.view.accessibility.AccessibilityNodeInfo as Node

/** Only read the fresh external compose window. No mailbox, account picker or screenshots. */
internal class ThunderbirdCompose(private val root: Node) {
  companion object {
    const val PACKAGE = "net.thunderbird.android"
    private fun composeIntent(to: String) = Intent(Intent.ACTION_SENDTO, Uri.fromParts("mailto", to, null))
      .setPackage(PACKAGE)

    // Pass the recipient exactly once. Do not put subject/body in the URI.
    fun intent(draft: ThunderbirdDraft) = composeIntent(draft.to)
      .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NEW_DOCUMENT or Intent.FLAG_ACTIVITY_MULTIPLE_TASK)
      .putExtra(Intent.EXTRA_SUBJECT, draft.subject)
      .putExtra(Intent.EXTRA_TEXT, draft.body)

    fun available(context: Context) = runCatching {
      composeIntent("check@example.invalid").resolveActivity(context.packageManager)?.packageName == PACKAGE
    }.getOrDefault(false)

    private fun Node.value() = if (isShowingHintText) "" else text?.toString().orEmpty()
    private fun Node.fields(id: String) = findAccessibilityNodeInfosByViewId("$PACKAGE:id/$id")
      .filter { it.packageName?.toString() == PACKAGE && it.windowId == windowId }
    fun composing(node: Node) = node.packageName?.toString() == PACKAGE &&
      node.fields("subject").size == 1 && node.fields("message_content").singleOrNull()?.isEditable == true &&
      node.fields("message_view").isEmpty()

    private val diagnosticFields = listOf("identity", "to", "cc", "bcc", "recipient_expander", "subject",
      "message_content", "upper_signature", "lower_signature", "upper_signature_html_preview",
      "lower_signature_html_preview", "attachment_name", "quoted_text", "send")
    fun controls(root: Node) = if (!composing(root)) "no compose form" else
      diagnosticFields.joinToString(" ") { "$it=${root.fields(it).size}" }

    fun observeStatus(node: Node, receipt: ThunderbirdReceipt, now: Long): Boolean {
      if (node.packageName?.toString() != PACKAGE) return false
      node.fields("snackbar_text").filter { it.isVisibleToUser }.forEach { receipt.observe(now, it.value()) }
      // Read the platform dialog message only, never free text in the editor or mailbox.
      node.findAccessibilityNodeInfosByViewId("android:id/message")
        .filter { it.isVisibleToUser && it.packageName?.toString() == PACKAGE && it.windowId == node.windowId }
        .forEach { receipt.observe(now, it.value()) }
      return node.fields("snackbar_action").any { it.isVisibleToUser }
    }
  }

  val window = root.windowId
  init { check(composing(root)) { "请保持 Thunderbird 写信页在前台" } }
  private fun one(id: String): Node = root.fields(id).singleOrNull()?.takeUnless { it.isPassword }
    ?: error("无法核对 Thunderbird 写信页的 $id")
  private fun field(id: String) = one(id).also {
    check(it.isEditable && it.isEnabled) { "无法读取 Thunderbird 写信栏" }
  }.value()

  val expanded get() = root.fields("cc").size == 1 && root.fields("bcc").size == 1
  val hasStatus get() = listOf("snackbar_text", "snackbar_action").any { root.fields(it).isNotEmpty() }
  fun expand(): Boolean {
    if (expanded) return false
    val button = root.fields("recipient_expander").singleOrNull() ?: return false
    if (!button.isVisibleToUser || !button.isEnabled || !button.isClickable) return false
    check(button.performAction(Node.ACTION_CLICK)) { "无法展开抄送和密送栏" }
    return true
  }

  fun verify(draft: ThunderbirdDraft): String {
    val identity = one("identity").value()
    // ScrollView can keep off-screen views in the tree. Check those as well.
    val signature = listOf("upper_signature", "lower_signature").any { id -> root.fields(id).any { it.value().isNotEmpty() } } ||
      listOf("upper_signature_html_preview", "lower_signature_html_preview").any { root.fields(it).isNotEmpty() }
    check(!signature) { "Thunderbird 自动添加了签名，请关闭自动签名后重新核对" }
    val extras = root.fields("attachments").any { it.childCount != 0 } ||
      listOf("attachment_name", "attachment_delete", "quoted_text", "quoted_html", "quoted_text_bar",
        "quoted_text_show").any { root.fields(it).isNotEmpty() }
    val fields = ThunderbirdFields(identity, field("to"), field("cc"), field("bcc"),
      field("subject"), field("message_content"), extras)
    check(draft.matches(fields)) { "请核对 Thunderbird 发件身份、收件人、抄送、密送和邮件内容" }
    sendButton()
    return identity
  }

  private fun sendButton() = one("send").also {
    check(it.isVisibleToUser && it.isEnabled && it.isClickable) { "无法确认 Thunderbird 发送按钮" }
  }

  fun sendOnce(draft: ThunderbirdDraft, expectedIdentity: String, persistAttempt: () -> Unit) {
    check(verify(draft) == expectedIdentity) { "Thunderbird 发件账号已变化" }
    val button = sendButton()
    check(button.refresh() && button.isVisibleToUser && button.isEnabled && button.isClickable &&
      button.viewIdResourceName == "$PACKAGE:id/send" && button.windowId == window) { "Thunderbird 发送按钮已变化" }
    persistAttempt()
    check(button.performAction(Node.ACTION_CLICK)) { "无法确认 Thunderbird 发送动作" }
  }
}
