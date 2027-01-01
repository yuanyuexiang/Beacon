package com.beacon.executor

import android.view.accessibility.AccessibilityNodeInfo as Node

/** Read-only navigation. Each transition expects a specific Thunderbird surface.
 * No generic matching of buttons, coordinates, searching the inbox or account switching. */
internal class ThunderbirdSentFolder(private val match: ThunderbirdSentMatch) {
  enum class Step { LIST, DRAWER, SENT, MESSAGE, DETAILS, RETURN, DONE }
  private var step = Step.LIST
  private var stableRow: Node? = null
  private var listWindow: Int? = null

  companion object {
    private const val PKG = ThunderbirdCompose.PACKAGE
    private fun Node.id() = viewIdResourceName?.removePrefix("$PKG:id/")
    private fun Node.nodes(id: String) = findAccessibilityNodeInfosByViewId("$PKG:id/$id")
      .filter { it.packageName?.toString() == PKG && it.windowId == windowId }
    private fun Node.single(id: String) = nodes(id).singleOrNull()
    private fun Node.value() = text?.toString().orEmpty()
    private fun Node.children() = (0 until childCount).mapNotNull { getChild(it) }
    private fun Node.descendants(): List<Node> {
      val result = mutableListOf<Node>()
      fun walk(node: Node, depth: Int) {
        check(depth <= 18 && result.size < 256 && node.packageName?.toString() == PKG && node.windowId == windowId)
        result.add(node)
        node.children().forEach { walk(it, depth + 1) }
      }
      walk(this, 0)
      return result
    }
    private fun Node.click() {
      val originalId = viewIdResourceName
      check(refresh() && isVisibleToUser && isEnabled && isClickable && packageName?.toString() == PKG &&
        viewIdResourceName == originalId && performAction(Node.ACTION_CLICK))
    }

    private fun Node.bodyParts(): List<String> {
      // WebView accessibility text is exposed by virtual descendants without resource IDs.
      val nodes = descendants()
      if (nodes.none { it.className?.toString() == "android.webkit.WebView" }) return emptyList()
      return nodes.filter { it.childCount == 0 && !it.isPassword }.map { it.value() }.filter { it.isNotEmpty() }
    }

    fun diagnostics(root: Node): String {
      if (root.packageName?.toString() != PKG) return "no Thunderbird window"
      val details = root.single("message_details_list")
      val message = root.single("message_view")
      return when {
        details != null -> "details date=${details.nodes("date").size} addresses=${details.nodes("email").size} folders=${details.nodes("folder_name").size}"
        message != null -> "message subject=${message.nodes("subject").size} bodyParts=${message.single("message_container")?.bodyParts()?.size ?: 0}"
        root.single("message_list") != null -> "list title=${root.nodes("toolbarTitle").size} navigation=${root.nodes("navigation_drawer_layout").size}"
        else -> "no message surface"
      }
    }
  }

  private fun openDrawer(root: Node) {
    if (root.single("message_list") == null || root.single("navigation_drawer_layout") == null) return
    val toolbar = root.single("toolbar") ?: return
    val navigation = toolbar.children().singleOrNull {
      it.className?.toString() == "android.widget.ImageButton" && it.viewIdResourceName == null && it.isClickable
    } ?: return
    listWindow = root.windowId
    if (root.single("navigation_drawer_content")?.isVisibleToUser != true) navigation.click()
    step = Step.DRAWER
  }

  private fun selectFolder(root: Node, back: () -> Boolean) {
    val drawer = root.single("navigation_drawer_content")?.takeIf { it.isVisibleToUser } ?: return
    val nodes = drawer.descendants().filter { it.isVisibleToUser }
    val account = nodes.filter { '@' in it.value() }.singleOrNull() ?: return
    check(match.account(account.value()))
    val folder = nodes.singleOrNull { it.value() in ThunderbirdSentMatch.folders } ?: return
    val item = folder.parent ?: return
    if (item.isSelected) {
      check(back())
    } else {
      check(item.className?.toString() == "android.view.View" && item.children().any { it.value() == folder.value() })
      item.click()
    }
    step = Step.SENT
  }

  private fun Node.candidate(): Boolean {
    val subject = single("subject")?.value() ?: return false
    val date = single("date")?.value() ?: return false
    if (!match.candidate(subject, date)) return false
    return match.candidate(subject, date, single("preview")?.value().orEmpty())
  }

  private fun openMessage(root: Node) {
    if (root.single("navigation_drawer_content")?.isVisibleToUser == true ||
      root.single("toolbarTitle")?.value() !in ThunderbirdSentMatch.folders) return
    val list = root.single("message_list") ?: return
    // No scrolling or opening successive guesses. An ambiguous row cannot prove this attempt.
    val candidates = list.children().filter { row ->
      row.isVisibleToUser && row.isClickable && row.candidate()
    }
    check(candidates.size <= 1)
    val row = candidates.singleOrNull()
    val previous = stableRow
    stableRow = row
    if (row == null || previous != row) return
    check(row.parent == list && row.refresh() && row.candidate())
    row.click()
    step = Step.MESSAGE
  }

  private fun message(root: Node, back: () -> Boolean) {
    val view = root.nodes("message_view").singleOrNull { it.isVisibleToUser } ?: return
    val header = view.single("header_container") ?: return
    val subject = header.single("subject")?.value() ?: return
    val body = view.single("message_container")?.bodyParts() ?: return
    if (body.isEmpty() || !match.content(subject, body.joinToString("\n"))) return
    check(view.nodes("attachment_name").isEmpty())
    val participants = header.single("participants_container") ?: return
    if (step == Step.RETURN) {
      back()
      step = Step.DONE
    } else {
      participants.click()
      step = Step.DETAILS
    }
  }

  private fun details(root: Node, now: Long, back: () -> Boolean) {
    val details = root.single("message_details_list") ?: return
    val items = details.descendants()
    val fields = items.filter { it.id() == "title" || it.id() == "email" }
    if (fields.map { it.id() } != listOf("title", "email", "title", "email")) return
    val titles = listOf(fields[0].value(), fields[2].value())
    val addresses = listOf(fields[1].value(), fields[3].value())
    val date = details.single("date")?.value() ?: return
    val folder = details.single("folder_name")?.value() ?: return
    check(match.details(folder, titles, addresses, date, now))
    check(back())
    step = Step.RETURN
  }

  /** Run on the service main thread. The caller enforces a short deadline and unlock state. */
  fun advance(root: Node, now: Long, back: () -> Boolean): Boolean {
    check(root.packageName?.toString() == PKG && !ThunderbirdCompose.composing(root))
    if (step != Step.DETAILS && listWindow != null && root.windowId != listWindow) {
      if (step == Step.RETURN && root.single("message_details_list") != null) return false
      error("Thunderbird window changed")
    }
    when (step) {
      Step.LIST -> openDrawer(root)
      Step.DRAWER -> selectFolder(root, back)
      Step.SENT -> openMessage(root)
      Step.MESSAGE, Step.RETURN -> message(root, back)
      Step.DETAILS -> details(root, now, back)
      Step.DONE -> Unit
    }
    return step == Step.DONE
  }
}
