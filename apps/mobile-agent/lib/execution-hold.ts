import { isMailChannel } from './channels';

export type ExecutionHold = {
  id: string;
  task_id: string;
  status: 'claimed' | 'sending' | 'unknown';
  wait_seconds: number;
  channel?: string;
  engine?: string;
  reason_code?: string;
};

export type LocalResult = {
  id: string;
  phase: string;
  outcome?: string;
  reported?: boolean;
  reason_code?: string;
};

// 本机只显示最近 20 条记录，较早的待核对邮件仍从平台读取。
export function mailReview(reviews?: ExecutionHold[]) {
  return reviews?.find(item => item.status === 'unknown' && isMailChannel(item.channel));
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
