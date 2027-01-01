package com.beacon.executor

import android.content.Context
import android.os.PowerManager

/** Only bridges an automatic task's trip through another app. Never wake a sleeping phone. */
internal class TaskScreen(private val acquire: (Long) -> (() -> Unit)?) {
  private var release: (() -> Unit)? = null

  fun start(automatic: Boolean, unlocked: Boolean) {
    if (!automatic || !unlocked || release != null) return
    // Power management is best effort and must never change the outcome of a message.
    try { release = acquire(120_000L) } catch (_: RuntimeException) { }
  }

  fun stop() {
    val finish = release ?: return
    release = null
    try { finish() } catch (_: RuntimeException) { }
  }

  companion object {
    // FLAG_KEEP_SCREEN_ON belongs to Beacon's window. We cannot set it on a channel's
    // window. Use a bounded screen lock only here, without wake-up or on-after-release flags.
    @Suppress("DEPRECATION")
    fun forTask(context: Context) = TaskScreen { timeout ->
      val power = context.getSystemService(PowerManager::class.java)
      val level = PowerManager.SCREEN_BRIGHT_WAKE_LOCK
      if (!power.isWakeLockLevelSupported(level)) null
      else {
        val lock = power.newWakeLock(level, "Beacon:ChannelTask")
        lock.setReferenceCounted(false)
        lock.acquire(timeout)
        val finish: () -> Unit = { if (lock.isHeld) lock.release() }
        finish
      }
    }
  }
}
