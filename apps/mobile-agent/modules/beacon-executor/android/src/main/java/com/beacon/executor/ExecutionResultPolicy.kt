package com.beacon.executor

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

internal object ExecutionResultPolicy {
  // Only call with a platform dialog, never arbitrary received chat text.
  fun whatsappDialog(text: String, inviteVisible: Boolean): String? {
    val t = text.lowercase()
    if (inviteVisible && (t.contains("没有 whatsapp") || t.contains("isn't on whatsapp") || t.contains("is not on whatsapp") || t.contains("not registered"))) return "not_registered"
    if (t.contains("无法连接") || t.contains("couldn't connect") || t.contains("could not connect")) return "network_error"
    return null
  }
  fun resultReason(existing: String?, status: String, detail: String): String =
    existing?.takeUnless { it.isBlank() || it == "null" } ?: reason(status, detail)
  fun reason(status: String, detail: String): String = when {
    status == "unknown" -> "send_unconfirmed"
    status == "sent" -> "sent"
    status == "request_submitted" -> "request_submitted"
    detail.contains("无法连接") || detail.contains("网络") -> "network_error"
    detail.contains("登录") || detail.contains("账号受限") -> "account_action_required"
    detail.contains("好友") || detail.contains("建立连接") -> "connection_required"
    status == "unavailable" -> "messaging_unavailable"
    detail.contains("目标电话号码") || detail.contains("核对目标") -> "target_unverified"
    detail.contains("入口") || detail.contains("输入框") -> "entry_not_found"
    else -> "execution_error"
  }
  // The send step may still click after its caller stops waiting. Only a step that was cancelled
  // before it started is provably unsent; every other timeout there must be reconciled by a person.
  fun sendStepError(error: Throwable): Throwable =
    if (error is UiTimeout && error.mayHaveRun) SendUncertain("发送步骤超时，可能已点击发送；请核对聊天，不会重复发送") else error
  // Once the send action may have been dispatched, any interruption is unknown, never failed or
  // retryable. Genuine pre-send failures keep their specific outcome.
  fun interrupted(clickPersisted: Boolean, error: Throwable): String = when {
    clickPersisted || error is SendUncertain -> "unknown"
    error is ExecutionFailure -> error.outcome
    error is ContactUnavailable -> "unavailable"
    error is NeedsPhoneAction -> "needs_action"
    else -> "failed"
  }
}

internal class ExecutionFailure(val reason: String, val outcome: String, message: String) : Exception(message)

/** The send step may have reached the app. Recorded as unknown; never failed, never retried. */
internal class SendUncertain(message: String) : Exception(message)

/** Main-thread work did not finish in time. [mayHaveRun] is false only when it can never run. */
internal class UiTimeout(val mayHaveRun: Boolean) : Exception(
  if (mayHaveRun) "页面操作超时，该操作可能仍在执行" else "页面响应超时，本步骤已取消且未执行"
)

/**
 * One bounded call executed by another thread (the Android main looper). The runner and the waiter
 * race on a single state, so a call the waiter cancels can never start later. FutureTask.cancel()
 * cannot prove that: it also returns true while the work is already running.
 */
internal class UiCall<T>(private val work: () -> T) : Runnable {
  private val state = AtomicInteger(PENDING)
  private val done = CountDownLatch(1)
  @Volatile private var value: Any? = null
  @Volatile private var failure: Throwable? = null

  override fun run() {
    if (!state.compareAndSet(PENDING, STARTED)) return
    try {
      value = work()
    } catch (t: Throwable) {
      failure = t
    } finally {
      done.countDown()
    }
  }

  @Suppress("UNCHECKED_CAST")
  fun await(timeout: Long, unit: TimeUnit): T {
    val finished = try { done.await(timeout, unit) } catch (_: InterruptedException) {
      Thread.currentThread().interrupt()
      false
    }
    if (!finished) {
      if (state.compareAndSet(PENDING, CANCELLED)) throw UiTimeout(false)
      // Started: it may still act after this thread stops waiting.
      if (done.count > 0L) throw UiTimeout(true)
    }
    failure?.let { throw it }
    return value as T
  }

  private companion object {
    const val PENDING = 0
    const val STARTED = 1
    const val CANCELLED = 2
  }
}
