import { AutoAdmission, ContactAssessment } from "@/lib/contact-ranking";
export type Touchpoint = {
  channel: string;
  result: "sent" | "submitted" | "replied" | "failed" | "unknown" | "needs_action";
  at: string;
  contact_ref: string | null;
  operator: string | null;
  source: string;
  task_id: string | null;
  contact_id: string | null;
};
export type Progress = {
  status: string;
  last_contact_at?: string | null;
  contact_selected?: boolean;
  content_selected?: boolean;
  task_id?: string | null;
  contact_id?: string | null;
  draft_id?: string | null;
  touchpoints?: Touchpoint[];
  touched_channels?: string[];
  unknown_channels?: string[];
  last_outbound_at?: string | null;
  last_reply_at?: string | null;
  unanswered_days?: number | null;
  unanswered_over_3d?: boolean;
};
export const PROGRESS: Record<string, string> = { completed: "已完成", recorded: "已有沟通记录", not_started: "未准备", preparing: "准备中", pending: "待执行", awaiting_send: "待确认发送", queued: "排队中", sending: "发送中", send_failed: "发送失败", send_unknown: "结果待查询", waiting_reply: "等待回复", follow_due: "待跟进", replied: "已回复", paused: "已暂停", suppressed: "已抑制", phone_action: "需要手机处理", waiting_acceptance: "等待接受请求" };
export const CHANNELS = [{ value: "email", label: "邮件" }, { value: "whatsapp", label: "WhatsApp" }, { value: "facebook", label: "Facebook" }, { value: "instagram", label: "Instagram" }, { value: "linkedin", label: "LinkedIn" }, { value: "tiktok", label: "TikTok" }, { value: "other_social", label: "YouTube／X 等主页" }, { value: "phone", label: "电话" }, { value: "contact_form", label: "联系表单" }];
export const MODES = [{ value: "manual", label: "人工执行" }, { value: "gmail", label: "Gmail 接口" }, { value: "mobile", label: "手机执行" }];
export type Contact = { contact_conditions?: {status: string; missing: string[]; record?: {purpose?: string} | null}; auto_admission?: AutoAdmission | null; recommendation?: ContactAssessment | null; id: string; channel: string; contact_ref: string | null; contact_source: string | null; contact_usable: string; eligibility: string; rule_version?: string | null; evidence?: string | null; review_due_at?: string | null; suppressed: boolean };
export type Message = { channel?: string | null; recipient_id?: string | null; subject?: string; rationale?: string; missing?: string[]; sources?: {id: string; text: string}[]; engine?: string; analysis_id?: string | null; mode?: "menu_inquiry" | "menu_analysis"; id: string; version: number; body_text: string | null; approved: boolean; reason: string | null };
export type CommunicationTask = { id: string; lead_id: string; eligibility_id: string; content_id: string; channel: string; status: string; status_reason: string | null; execution_mode: string; assigned_to: string | null; follow_up_at: string | null; sent_at: string | null; preparation_group_id?: string | null };
export type LeadContext = { lead: { id: string; name: string; website: string | null; address: string | null; postcode: string | null }; contacts: Contact[]; contents: Message[]; analyses: { id: string; version: number; facts: string[]; label?: string }[]; tasks: CommunicationTask[]; progress: Progress; drafts?: Draft[] };
export type Draft = { queued?: boolean; id: string; lead_id: string; channel: string; execution_mode: string; eligibility_id: string | null; content_id: string | null; assigned_to: string | null; follow_up_at: string | null; purpose: string; notes: string | null; status: string; task_id: string | null; blockers: string[]; context: LeadContext };
export type Prepared = { lead_id: string; name?: string; draft: Draft | null; existing_task?: CommunicationTask | null; error?: string; activated_task_id?: string };
export type Assignee = { username: string; display_name: string | null };
export function safeReturnTo(value?: string | null): string {
  if (!value || !value.startsWith("/") || value.includes("\\")) return "/leads";
  try { const url = new URL(value, "https://beacon.local"); return url.origin === "https://beacon.local" && (url.pathname === "/leads" || /^\/leads\/[a-f0-9-]{36}$/.test(url.pathname)) ? url.pathname + url.search + url.hash : "/leads"; } catch { return "/leads"; }
}
export function taskLink(options: { lead?: string; contact?: string | null; task?: string | null; draft?: string | null; batch?: string; channel?: string; preparation?: string; returnTo?: string; tab?: string }): string {
  const query = new URLSearchParams();
  Object.entries(options).forEach(([key, value]) => { if (value) query.set(key, key === "returnTo" ? safeReturnTo(value) : value); });
  return "/tasks?" + query.toString();
}
