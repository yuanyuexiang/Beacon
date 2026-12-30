import { api } from "./api";
export type WorkflowUsage = { calls: number; failed: number; tokens: number; reported: number };
export function usageLabel(usage?: WorkflowUsage | null) {
  if (!usage?.calls) return "暂无 AI 调用记录";
  const tokens = usage.reported ? `${usage.tokens.toLocaleString("zh-CN")} tokens（${usage.reported} 次有用量）` : "未返回用量";
  return `AI 调用 ${usage.calls} 次 · 失败 ${usage.failed} 次 · ${tokens}`;
}
export function etaLabel(task:ListWorkflow) {
  const seconds = Number(task.results[task.step]?.eta_seconds);
  if(!["running","pending"].includes(task.status) || !Number.isFinite(seconds) || seconds<=0) return "";
  return `按最近一批速度，当前步骤预计还需 ${Math.ceil(seconds/60)} 分钟`;
}
export type EnrichPhase = "sync" | "review" | "email_backfill";

export function enrichmentRequest(phase: EnrichPhase, selected: string[]) {
  // 省略 lead_ids 是旧接口的整批模式，网页必须始终发送明确范围。
  if (!selected.length || selected.length > 5000) throw new Error("请明确选择 1 至 5000 家门店");
  return { kind: "enrich", phase, lead_ids: selected };
}

export type ListWorkflow = {
  id: string; batch_id: string; kind: "create" | "enrich" | "append";
  status: "pending" | "running" | "failed" | "completed" | "cancelled";
  step: number; steps: string[]; params: { ai_usage?: WorkflowUsage; background?: boolean; phase?: EnrichPhase; lead_ids?: string[]; authority_name?: string; sample_n?: number | null; business_type_ids?: number[] };
  results: Record<string, unknown>[]; error: string | null;
};
export const workflowBlocksActions = (task: ListWorkflow | null) => !!task && ["pending", "running"].includes(task.status);
export const workflowUnfinished = (task: ListWorkflow | null) => !!task && !["completed", "cancelled"].includes(task.status);
export const WORKFLOW_TITLES: Record<string, string> = { pool: "从门店池选入商户", fsa: "获取商户", overture: "匹配 Overture 资料", google_sync: "Google 来源资料同步", google: "网站资料同步", screen: "客户筛选策略", contacts: "查找联系方式", email_backfill: "补查缺失邮箱" };

export const SOURCE_SYNC_DESCRIPTION = "从 Overture 和 Google Places 同步资料，自动记录可识别的电话、邮箱和社媒账号。归属不明的号码留待核对。Google 查询可能产生费用。";
export const WEBSITE_LOOKUP_HINT = "如需继续从官网补充邮箱、电话或社媒账号，请点「查找联系方式」。";

// 旧任务没有联系方式统计。同步新增数按联系方式计，不能替代名单当前的门店数。
export function sourceContactSummary(result?: Record<string, unknown>) {
  const created = result?.source_contacts_created;
  const held = result?.source_phones_held;
  return [
    typeof created === "number" ? `新增联系方式 ${created} 项` : "",
    typeof held === "number" && held > 0 ? `${held} 个号码待核对` : "",
  ].filter(Boolean).join("，");
}

export function backfillSummary(scopeCount: unknown, totals: Record<string, number>) {
  const scope = typeof scopeCount === "number" ? `范围 ${scopeCount} 家，` : "";
  if (totals.total == null) return "正在核对符合条件的门店";
  if (totals.total === 0) return `${scope}没有符合补查条件的门店`;
  const pending = (totals.pending ?? 0) + (totals.running ?? 0);
  return [
    `${scope}安排扫描 ${totals.total} 家`,
    `新增 ${totals.emails_added ?? 0} 个邮箱，涉及 ${totals.stores_added ?? 0} 家门店`,
    `执行时跳过 ${totals.skipped ?? 0} 家，待处理 ${pending} 家`,
    totals.read_partial ? `部分读取 ${totals.read_partial} 家` : "",
    totals.read_failed ? `读取失败 ${totals.read_failed} 家` : "",
    totals.failed && !totals.read_partial && !totals.read_failed ? `任务失败 ${totals.failed} 家` : "",
  ].filter(Boolean).join("。");
}

export function workflowSummary(stage: string, result?: Record<string, unknown>): string | undefined {
  if (!result) return undefined;
  if (stage === "fsa" || stage === "pool") return `名录 ${result.fetched} 家，已有 ${result.already_in_list ?? 0} 家，剩余可选 ${result.pool} 家，本次选入 ${result.selected} 家（新增 ${result.created}，关联已有 ${result.linked}）`;
  if (stage === "overture") return result.note ? String(result.note) : [
    `匹配 ${result.matched}/${result.leads} 家`, `补官网 ${result.website_set} 家`, `有电话 ${result.phone_found} 家`,
    typeof result.email_found === "number" ? `有邮箱 ${result.email_found} 家` : "",
  ].filter(Boolean).join("，");
  if (stage === "google_sync") return [
    `本轮补充 ${result.synced ?? 0} 家，待重试 ${result.retry ?? 0} 家，剩余 ${result.remaining ?? 0} 家`,
    result.note, sourceContactSummary(result), "来源网站可直接使用",
  ].filter(Boolean).join("；");
  if (stage === "google") return [`网站来源同步 ${result.synced ?? 0} 家`, result.note, sourceContactSummary(result)].filter(Boolean).join("；");
  if (stage === "screen") return "按保存的策略预筛，人工确认保留；待复核继续查找联系方式";
  const t = result.totals as Record<string, number> | undefined;
  if (t && stage === "email_backfill") return backfillSummary(result.scope_count, t);
  if (t && stage === "contacts" && "read_complete" in t) return `读取完成 ${t.read_complete}，部分读取 ${t.read_partial ?? 0}，读取失败 ${t.read_failed ?? 0}${t.no_website ? `，无官网 ${t.no_website}` : ""}${t.read_unknown ? `，读取情况待确认 ${t.read_unknown}` : ""}；找到联系方式 ${t.with_contacts ?? 0} 家${"with_email" in t ? `（邮箱 ${t.with_email ?? 0}，电话 ${t.with_phone ?? 0}，社媒／WhatsApp ${t.with_social ?? 0}；可重复计入）` : ""}${"ai_pending" in t ? `，AI 推荐 ${t.with_recommended ?? 0} 家，待判断 ${t.ai_pending ?? 0} 家` : ""}${"auto_admitted" in t ? `；自动核验通过 ${t.auto_admitted ?? 0} 家` : ""}；待处理 ${(t.pending ?? 0) + (t.running ?? 0)}`;
  return t ? `成功 ${t.succeeded ?? 0}，失败 ${t.failed ?? 0}，待处理 ${(t.pending ?? 0) + (t.running ?? 0)}` : undefined;
}

// FSA 全量名单可能超过单页 500 条；读完整名单后统一展示与统计。
export async function getAllBatchLeads<T>(key: string): Promise<T[]> {
  const rows: T[] = [];
  for (let offset = 0; ; offset += 500) {
    const page = await api<T[]>(`/api/leads?batch_key=${encodeURIComponent(key)}&limit=500&offset=${offset}`);
    rows.push(...page);
    if (page.length < 500) return rows;
  }
}

export function contactFailureLabel(error: string): string {
  if (/SSL|TLS|CERTIFICATE/i.test(error)) return "HTTPS／SSL 连接中断或证书错误";
  if (/timeout|timed out/i.test(error)) return "网站连接或读取超时";
  if (/HTTP 403/.test(error)) return "网站拒绝访问（403）";
  if (/HTTP 429/.test(error)) return "网站限制访问频率（429）";
  if (/HTTP 5\d\d/.test(error)) return "网站或上游网关异常（5xx）";
  if (/HTTP 404/.test(error)) return "页面不存在（404）";
  if (/Connect|DNS|NameResolution|gaierror/i.test(error)) return "网络连接或域名解析失败";
  if (/HTTP 200/.test(error)) return "链接内容不是可读取的网页";
  return "页面未完全读取，展开查看记录";
}
