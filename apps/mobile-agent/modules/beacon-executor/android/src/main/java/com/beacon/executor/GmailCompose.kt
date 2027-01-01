package com.beacon.executor

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.view.accessibility.AccessibilityNodeInfo as Node

/** All inspection is confined to the fresh Gmail compose form. No From or account picker. */
internal class GmailCompose(private val root: Node) {
  companion object {
    const val PACKAGE = "com.google.android.gm"
    fun intent(draft: GmailDraft) = Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:"))
      .setPackage(PACKAGE)
      // NEW_TASK alone may foreground an older compose and silently drop the new extras.
      .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NEW_DOCUMENT or Intent.FLAG_ACTIVITY_MULTIPLE_TASK)
      .putExtra(Intent.EXTRA_EMAIL, arrayOf(draft.to))
      .putExtra(Intent.EXTRA_SUBJECT, draft.subject)
      .putExtra(Intent.EXTRA_TEXT, draft.body)

    fun checkAvailable(context: Context, intent: Intent) {
      check(intent.resolveActivity(context.packageManager)?.packageName == PACKAGE) {
        "无法打开 Gmail 写信页，请检查手机上是否已安装并启用 Gmail"
      }
    }
    private fun Node.value() = if (isShowingHintText) "" else text?.toString().orEmpty()
    private fun Node.children() = (0 until childCount).map { getChild(it) ?: error("无法核对 Gmail 控件") }
    private fun Node.visible(id: String) =
      findAccessibilityNodeInfosByViewId("$PACKAGE:id/$id").filter { it.isVisibleToUser }
    fun composing(node: Node) = node.packageName?.toString() == PACKAGE && node.visible("compose_area_layout").isNotEmpty()

    fun controls(root: Node) = listOf("compose_area_layout", "compose_toolbar", "peoplekit_autocomplete_bar_to",
      "peoplekit_chip", "add_cc_bcc", "peoplekit_autocomplete_bar_cc", "peoplekit_autocomplete_bar_bcc",
      "subject", "compose_body_parent", "send").joinToString(" ") { "$it=${root.visible(it).size}" }

    // Only inspect transient snackbar fields. A Sent folder title or a mail subject is not a receipt.
    fun observeStatus(node: Node, receipt: GmailReceipt, now: Long): Boolean {
      if (node.packageName?.toString() != PACKAGE) return false
      for (id in listOf("snackbar_text", "snackbar_message")) {
        node.visible(id).forEach { receipt.observe(now, it.value()) }
      }
      return node.visible("snackbar_action").any { it.value().lowercase() in setOf("undo", "撤销", "撤消") }
    }
  }

  val window = root.windowId
  private fun one(id: String) = root.visible(id).singleOrNull() ?: error("无法核对 Gmail 写信页的 $id")
  init {
    check(root.packageName?.toString() == PACKAGE) { "请保持 Gmail 在前台" }
    one("compose_area_layout")
    one("compose_toolbar")
  }
  val expanded get() = root.visible("peoplekit_autocomplete_bar_cc").size == 1 &&
    root.visible("peoplekit_autocomplete_bar_bcc").size == 1
  val canExpand get() = root.visible("add_cc_bcc").singleOrNull()?.isEnabled == true
  val hasStatus get() = listOf("snackbar_text", "snackbar_message", "snackbar_action").any { root.visible(it).isNotEmpty() }
  fun expand() {
    if (!expanded) check(one("add_cc_bcc").performAction(Node.ACTION_CLICK)) { "无法核对 Gmail 抄送和密送" }
  }

  private fun recipients(field: String): List<String> {
    val addresses = mutableListOf<String>()
    var editors = 0
    fun read(n: Node) {
      check(n.isVisibleToUser && !n.isPassword) { "无法核对所有收件人" }
      when {
        n.isEditable -> {
          editors++
          if (n.value().isNotEmpty()) addresses.add(n.value())
        }
        n.viewIdResourceName in setOf("$PACKAGE:id/${field}_prefix_text", "$PACKAGE:id/peoplekit_autocomplete_to_prefix") -> Unit
        n.viewIdResourceName == "$PACKAGE:id/peoplekit_chip" -> addresses.add(
          GmailDraft.chip(n.value(), n.contentDescription?.toString().orEmpty()) ?: error("收件人标签未显示完整邮箱")
        )
        n.childCount > 0 -> n.children().forEach(::read)
        else -> error("无法核对全部收件人")
      }
    }
    read(one("peoplekit_autocomplete_bar_$field"))
    check(editors == 1 || editors == 0 && addresses.isNotEmpty()) { "无法核对邮箱输入栏" }
    return addresses
  }

  private fun body(): String {
    val fields = mutableListOf<Node>()
    fun visit(n: Node) {
      if (n.isEditable && n.isVisibleToUser && n.viewIdResourceName?.substringAfterLast('/') == "editor") fields.add(n)
      else n.children().forEach(::visit)
    }
    visit(one("compose_body_parent"))
    return fields.singleOrNull()?.value() ?: error("无法核对 Gmail 正文")
  }

  fun verifiedButton(draft: GmailDraft): Node {
    val attachment = listOf("attachments", "attachment", "attachment_tile", "attachment_name", "remove_attachment", "quoted_text")
      .any { root.visible(it).isNotEmpty() }
    val actual = GmailFields(recipients("to"), recipients("cc"), recipients("bcc"),
      one("subject").value(), body(), attachment)
    check(root.visible("peoplekit_chip").size == 1 && draft.matches(actual)) {
      "Gmail 收件人、主题或正文与确认内容不一致，请检查草稿及自动签名"
    }
    return one("send").also {
      check(it.windowId == window && it.packageName?.toString() == PACKAGE && it.isEnabled && it.isClickable) {
        "无法确认 Gmail 发送按钮"
      }
    }
  }

  fun sendOnce(draft: GmailDraft, persistAttempt: () -> Unit) {
    val button = verifiedButton(draft)
    check(button.refresh() && button.isVisibleToUser && button.isEnabled && button.isClickable &&
      button.viewIdResourceName == "$PACKAGE:id/send" && button.windowId == window) { "Gmail 发送按钮已变化" }
    persistAttempt()
    check(button.performAction(Node.ACTION_CLICK)) { "无法确认 Gmail 发送动作" }
  }
}
