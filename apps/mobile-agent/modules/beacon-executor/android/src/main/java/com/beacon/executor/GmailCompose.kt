package com.beacon.executor

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.accessibility.AccessibilityNodeInfo as Node

/** A single foreground Gmail window. Only the typed recipient may be selected. No inbox or account menus. */
internal class GmailCompose(private val root: Node) {
  companion object {
    const val PACKAGE = "com.google.android.gm"
    fun open(context: Context) {
      context.startActivity(Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:"))
        .setPackage(PACKAGE).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }
    fun version(context: Context): String {
      val version = context.packageManager.getPackageInfo(PACKAGE, 0).longVersionCode
      return "${android.os.Build.VERSION.SDK_INT}/$version"
    }
    private fun Node.value() = if (isShowingHintText) "" else text?.toString().orEmpty()
    private fun Node.children() = (0 until childCount).map { getChild(it) ?: error("无法核对 Gmail 控件") }
    private fun Node.write(value: String) {
      check(isEditable && isEnabled && value().isEmpty()) { "请先核对 Gmail 草稿和自动签名" }
      check(performAction(Node.ACTION_SET_TEXT, Bundle().apply {
        putCharSequence(Node.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, value)
      })) { "Gmail 不支持填写此项" }
    }
  }

  val window = root.windowId
  private fun nodes(id: String) = root.findAccessibilityNodeInfosByViewId("$PACKAGE:id/$id").filter { it.isVisibleToUser }
  private fun one(id: String) = nodes(id).singleOrNull() ?: error("请打开 Gmail 新邮件并展开抄送和密送")
  init {
    check(root.packageName?.toString() == PACKAGE) { "请保持 Gmail 在前台" }
    one("compose_area_layout")
    one("compose_toolbar")
  }
  val from = one("from_account_name").value().also {
    check(GmailMessage.address(it)) { "无法识别完整发件地址，请先在 Gmail 登录工作邮箱" }
  }
  val expanded get() = nodes("peoplekit_autocomplete_bar_cc").size == 1 && nodes("peoplekit_autocomplete_bar_bcc").size == 1
  fun expand() {
    if (!expanded) check(one("add_cc_bcc").performAction(Node.ACTION_CLICK)) { "无法展开抄送和密送" }
  }

  private fun recipients(field: String): Pair<Node?, List<String>> {
    val bar = one("peoplekit_autocomplete_bar_$field")
    val addresses = mutableListOf<String>()
    val editors = mutableListOf<Node>()
    fun read(n: Node) {
      check(n.isVisibleToUser && !n.isPassword) { "无法核对所有收件人" }
      when {
        n.isEditable -> {
          editors.add(n)
          if (n.value().isNotEmpty()) addresses.add(n.value())
        }
        n.viewIdResourceName in setOf("$PACKAGE:id/${field}_prefix_text", "$PACKAGE:id/peoplekit_autocomplete_to_prefix") -> Unit
        n.viewIdResourceName == "$PACKAGE:id/peoplekit_chip" -> addresses.add(
          GmailMessage.chip(n.value(), n.contentDescription?.toString().orEmpty()) ?: error("收件人标签未显示完整邮箱")
        )
        n.childCount > 0 -> n.children().forEach(::read)
        else -> error("请展开并核对所有收件人")
      }
    }
    read(bar)
    // Gmail removes the To editor from the tree once a chip loses focus.
    check(editors.size == 1 || editors.isEmpty() && addresses.isNotEmpty()) { "无法核对邮箱输入栏" }
    return editors.singleOrNull() to addresses
  }

  private fun editor(): Node {
    val fields = mutableListOf<Node>()
    fun visit(n: Node) {
      if (n.isEditable && n.isVisibleToUser && n.viewIdResourceName?.substringAfterLast('/') == "editor") fields.add(n)
      else n.children().forEach(::visit)
    }
    visit(one("compose_body_parent"))
    return fields.singleOrNull() ?: error("无法定位 Gmail 正文")
  }

  fun read(): GmailFields {
    val attachment = listOf("attachments", "attachment", "attachment_tile", "attachment_name", "remove_attachment", "quoted_text")
      .any { nodes(it).isNotEmpty() }
    return GmailFields(from, recipients("to").second, recipients("cc").second, recipients("bcc").second,
      one("subject").value(), editor().value(), attachment)
  }

  fun focusBody() {
    val field = editor()
    check(field.isFocused || field.performAction(Node.ACTION_FOCUS) || field.performAction(Node.ACTION_CLICK)) {
      "无法核对正文和自动签名"
    }
  }

  fun checkEmptyBody() {
    val field = editor()
    check(field.isFocused && field.value().isEmpty()) { "已有正文或自动签名，请在 Gmail 核对" }
  }

  fun focusTo() {
    val input = recipients("to").first ?: error("未找到收件人输入栏")
    check(input.isFocused || input.performAction(Node.ACTION_FOCUS)) { "无法输入收件人" }
  }

  fun fillTo(message: GmailMessage) {
    val draft = read()
    // When unfocused, the Gmail WebView exposes the placeholder as text.
    check(draft.blank || draft.body in setOf("写邮件", "Compose email") && draft.copy(body = "").blank) {
      "请核对已有草稿、附件或自动签名，不会覆盖原邮件"
    }
    val input = recipients("to").first ?: error("收件人输入栏已改变")
    check(input.isFocused) { "请核对收件人输入栏" }
    input.write(message.to)
  }

  fun confirmTo(message: GmailMessage) {
    val chip = nodes("peoplekit_chip")
    if (chip.isNotEmpty()) {
      check(chip.size == 1 && recipients("to").second == listOf(message.to)) { "收件人已变化" }
      return
    }
    val input = one("peoplekit_autocomplete_bar_to")
      .findAccessibilityNodeInfosByViewId("$PACKAGE:id/peoplekit_autocomplete_chip_group").singleOrNull()
      ?.children()?.singleOrNull { it.isEditable }
    check(input?.isFocused == true && input.value() == message.to) { "请核对输入的收件人" }
    val exact = nodes("peoplekit_listview_contact_method").singleOrNull { it.value().equals(message.to, true) }
      ?: error("未找到唯一完整匹配的邮箱，请核对收件人")
    check(PlatformAdapters.click(exact)) { "无法确认邮箱标签" }
  }

  fun focusSubject(message: GmailMessage) {
    check(recipients("to").second.singleOrNull()?.equals(message.to, true) == true &&
      nodes("peoplekit_chip").size == 1) { "收件人已变化" }
    check(one("subject").performAction(Node.ACTION_FOCUS)) { "无法定位主题" }
  }

  fun fillSubject(message: GmailMessage) {
    check(recipients("to").second.singleOrNull()?.equals(message.to, true) == true) { "收件人已变化" }
    one("subject").write(message.subject)
  }

  fun fillBody(message: GmailMessage) {
    check(one("subject").value() == message.subject &&
      recipients("to").second.singleOrNull()?.equals(message.to, true) == true) { "请核对收件人和主题" }
    checkEmptyBody()
    editor().write(message.body.replace("\r\n", "\n"))
  }

  fun verifiedButton(message: GmailMessage): Node {
    check(nodes("peoplekit_chip").size == 1 && message.matches(read())) { "Gmail 发件人、收件人、主题或正文有变化，请核对草稿" }
    return one("send").also { check(it.isEnabled && it.isClickable) { "未找到可用的发送按钮" } }
  }
}
