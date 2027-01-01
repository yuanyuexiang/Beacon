package com.beacon.executor

internal object TaskReturnPolicy {
  fun shouldReturn(outcome: String, unlocked: Boolean, targetForeground: Boolean, passwordVisible: Boolean): Boolean =
    outcome in setOf("sent", "submitted", "request_submitted", "unavailable", "failed", "needs_action") &&
      unlocked && targetForeground && !passwordVisible
}
