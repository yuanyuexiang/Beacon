package com.beacon.executor

internal object AutomaticPolicy {
  fun canClaim(enabled: Boolean, unlocked: Boolean, running: Boolean, unfinished: Boolean): Boolean =
    enabled && unlocked && !running && !unfinished

  // A reported unknown belongs to that message only. Never retry its external action.
  fun canContinue(outcome: String, reported: Boolean): Boolean =
    reported && outcome in setOf("sent", "submitted", "request_submitted", "unavailable", "failed", "needs_action", "unknown")
}
