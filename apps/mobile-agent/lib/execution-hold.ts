export type ExecutionHold = {
  id: string;
  task_id: string;
  status: 'claimed' | 'sending' | 'unknown';
  wait_seconds: number;
};

export type LocalResult = {
  id: string;
  phase: string;
  outcome?: string;
  reported?: boolean;
};

// undefined means the server hasn't supplied a queue snapshot (including older versions).
// Keep the local evidence, but don't count an already reconciled result as an outstanding job.
export function needsAttention(j: LocalResult, reviews?: ExecutionHold[]) {
  if (!j.reported) return true;
  if (j.outcome === 'unknown') return reviews === undefined || reviews.some(item => item.id === j.id);
  return j.outcome === 'failed' || j.outcome === 'needs_action';
}

export function recoveryStep(unfinished: boolean, hold?: ExecutionHold | null) {
  if (unfinished) return 'report';
  if (hold && hold.status !== 'unknown') return 'wait';
  return null;
}
