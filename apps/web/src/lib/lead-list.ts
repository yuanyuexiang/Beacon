import type { ContactPreview } from "./sales-workspace";
import type { Progress } from "./communication";

export const MENU_STATES: Record<string, string> = { missing: "暂未获取", analysis_failed: "分析失败", failed: "获取失败", fetching: "获取中", obtained: "已获取", analyzing: "分析中", needs_review: "待核对", reviewed: "已核对" };
export type ListSummary = {
  contacts?: ContactPreview[];
  contact_state?: string;
  needs_lookup?: boolean;
  scan_kind?: "source" | "contacts" | "email_backfill" | null;
  unconfirmed_sources?: number;
  unconfirmed_phones?: string[];
  updated_at?: string; activity_times?: Partial<Record<"website" | "contacts" | "menus" | "analysis", string | null>>; menu_status: string; channels: string[]; completeness?: Partial<Record<"website" | "contacts" | "menus" | "analysis", string>> };
export function leadNextAction(lead: { contact_count: number; communication_progress?: Progress; list_summary?: ListSummary | null }) {
  const p = lead.communication_progress;
  const status = p?.status || "not_started";
  if (status === "suppressed") return { text: "停止触达", target: "tasks" };
  if (status === "replied") return { text: "处理客户回复", target: "tasks" };
  if (status === "follow_due") return { text: "继续跟进", target: "tasks" };
  if (status === "waiting_reply") return { text: "查看回复／安排跟进", target: "tasks" };
  if (status === "paused") return { text: "查看暂停原因", target: "tasks" };
  if (status === "pending") return { text: "确认并执行触达", target: "tasks" };
  if (status === "send_unknown") return {text:"核对发送结果",target:"tasks"};
  if (["phone_action","send_failed"].includes(status)) return {text:"处理执行异常",target:"tasks"};
  if (["awaiting_send","queued","sending","waiting_acceptance","completed"].includes(status)) return {text:"查看执行进展",target:"tasks"};
  if (status === "recorded") return { text: "查看沟通记录", target: "tasks" };
  if (!lead.contact_count) return { text: lead.list_summary?.unconfirmed_phones?.length ? "核对来源号码" : "补充联系方式", target: "contacts" };
  if (status === "preparing" && p?.contact_selected === false) return { text: "选择联系方式", target: "prepare" };
  if (status === "preparing" && p?.content_selected === false) return { text: "填写消息并预览", target: "prepare" };
  if (status === "preparing") return { text: "继续准备消息", target: "prepare" };
  if (lead.list_summary?.menu_status === "needs_review") return { text: "核对菜单／准备文案", target: "detail" };
  if (["missing", "failed"].includes(lead.list_summary?.menu_status || "")) return { text: "准备菜单询问", target: "prepare" };
  return { text: "选择渠道并准备文案", target: "prepare" };
}

/** 工作顺序，不是成交概率；停止触达的门店始终最后。 */
export function leadPriority(lead: Parameters<typeof leadNextAction>[0]) {
  const state = lead.communication_progress?.status;
  if (state === "suppressed") return { rank: 9, reason: "已停止触达" };
  if (state === "replied") return { rank: 0, reason: "客户已回复，优先处理" };
  if (state === "send_unknown") return {rank:0,reason:"先核对发送结果"};
  if (["phone_action","send_failed","awaiting_send"].includes(state || "")) return {rank:1,reason:"处理待执行或异常任务"};
  if (["queued","sending","waiting_acceptance","completed"].includes(state || "")) return {rank:6,reason:"查看执行结果，避免重复触达"};
  if (state === "pending") return { rank: 1, reason: "已有任务待确认执行" };
  if (state === "follow_due") return { rank: 2, reason: "跟进已到期，先查看上次沟通" };
  if (state === "paused") return { rank: 2, reason: "需处理暂停原因" };
  if (state === "waiting_reply") return { rank: 6, reason: "等待回复，避免重复触达" };
  if (lead.contact_count && lead.list_summary?.menu_status === "reviewed") return { rank: 3, reason: "联系方式与已核对菜单已具备" };
  if (lead.contact_count) return { rank: 4, reason: "可继续准备文案" };
  return { rank: 5, reason: "需先补充联系方式" };
}
