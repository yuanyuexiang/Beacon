import { isLegacyGmailDraft, isMailChannel, isThunderbirdSend, type SenderSnapshot } from './channels';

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

// 本机完成与回执上传分别判断。断网时只补传回执。
export function completedLocally(j: LocalResult) {
  return j.outcome === 'sent' || j.outcome === 'submitted' ||
    j.outcome === 'request_submitted' || j.outcome === 'unavailable';
}

const outcomeLabels: Record<string, string> = {
  sent: '已发送', submitted: '已提交发送', failed: '未发送', unknown: '结果待核对',
  claimed: '待确认执行', preparing: '正在核对消息', preflight: '正在检查发送条件',
  click_attempted: '正在核对发送结果', needs_action: '需要手机处理',
  request_submitted: '请求已提交', unavailable: '已完成 · 不可联系',
};

export function executionLabel(j: LocalResult & { snapshot?: SenderSnapshot }, reviews?: ExecutionHold[]) {
  if (j.outcome === 'unknown' && !needsAttention(j, reviews)) return '结果见网页';
  if (isThunderbirdSend(j.snapshot)) {
    if (!j.outcome && j.phase === 'claimed') return '已确认';
    if (j.outcome === 'failed' && j.reason_code === 'thunderbird_send_failed') return '发送失败';
    if (j.outcome === 'unknown' && j.reason_code === 'thunderbird_compose_open') return '需要检查';
  }
  if (isLegacyGmailDraft(j.snapshot)) {
    if (j.outcome === 'unknown' && j.reason_code === 'gmail_draft_opened') return '邮件待核对';
    if (!j.outcome && j.phase === 'preflight') return '准备打开 Gmail';
    if (!j.outcome && j.phase === 'gmail_handoff') return '正在打开 Gmail';
  }
  return outcomeLabels[j.outcome || j.phase] || '处理中';
}

export function recoveryStep(unfinished: boolean, hold?: ExecutionHold | null) {
  if (unfinished) return 'report';
  if (hold && hold.status !== 'unknown') return 'wait';
  return null;
}
