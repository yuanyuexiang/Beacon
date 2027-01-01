package com.beacon.executor

import android.content.Context
import android.content.Intent
import android.net.Uri

/** Launch only Gmail's native composer. Do not inspect its protected views or press Send. */
internal object GmailCompose {
  const val PACKAGE = "com.google.android.gm"

  fun intent(draft: GmailDraft) = Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:"))
    .setPackage(PACKAGE)
    // NEW_TASK alone can foreground an older compose window and silently drop the new extras.
    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NEW_DOCUMENT or Intent.FLAG_ACTIVITY_MULTIPLE_TASK)
    .putExtra(Intent.EXTRA_EMAIL, arrayOf(draft.to))
    .putExtra(Intent.EXTRA_SUBJECT, draft.subject)
    .putExtra(Intent.EXTRA_TEXT, draft.body)

  fun checkAvailable(context: Context, intent: Intent) {
    check(intent.resolveActivity(context.packageManager)?.packageName == PACKAGE) {
      "无法打开 Gmail 写信页，请检查手机上是否已安装并启用 Gmail"
    }
  }
}
