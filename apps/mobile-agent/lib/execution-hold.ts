export type ExecutionHold = {
  id: string;
  task_id: string;
  status: 'claimed' | 'sending' | 'unknown';
  wait_seconds: number;
  channel?: string;
  reason_code?: string;
};

export type LocalResult = {
  id: string;
  phase: string;
  outcome?: string;
  reported?: boolean;
  reason_code?: string;
};

// 平台标注已开始的协议 6 邮件，即使写信回执丢失或本机最近 20 条记录中已找不到它。
export function gmailDraftReview(reviews?: ExecutionHold[]) {
  return reviews?.find(item => item.status === 'unknown' && item.channel === 'gmail');
}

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
