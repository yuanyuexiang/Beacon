import type { ListSummary } from "./lead-list";

export type ContactPreview = {
  id: string;
  channel: string;
  contact_ref: string;
  contact_source?: string | null;
  contact_collected_at?: string | null;
  note?: string | null;
  selectable: boolean;
  reason?: string | null;
  recommended?: boolean;
};
export type SalesRow = { id: string; name: string; contact_count: number; website?: string | null; list_summary?: ListSummary | null };
export type ContactStats = { total: number; recorded: number; selectable: number; pending: number };
export const SCAN_STATES: Record<string, string> = {
  unsearched: "尚未查找", empty: "已查未找到", no_source: "暂无可查来源", skipped: "已跳过",
  partial: "部分页面失败", failed: "读取失败", unknown: "查找记录不明", found: "已查到",
};
export const CONTACT_VIEWS = [
  { label: "当前门店", value: undefined },
  { label: "已记录联系方式", value: "recorded" },
  { label: "有可选联系方式", value: "selectable" },
  { label: "待补查", value: "pending" },
];
export const SOCIAL = ["facebook", "instagram", "linkedin", "tiktok", "other_social"];
export const CONTACT_FILTERS = ["email", "phone", "whatsapp", "social", ...SOCIAL, "contact_form"];
export function scanText(row: SalesRow) {
  const summary = row.list_summary;
  const state = summary?.contact_state;
  const recorded = !!(row.contact_count || summary?.contacts?.length);
  const held = !!(summary?.unconfirmed_sources || summary?.unconfirmed_phones?.length);
  // 同步与官网查找是两种操作。旧版摘要可能只有候选数量，不能推断官网读取成功。
  if (summary?.scan_kind === "source" && state !== "skipped") {
    const lookup = row.website && summary.needs_lookup;
    if (recorded) return lookup ? "来源已同步 · 官网待查" : "来源已同步";
    if (held) return lookup ? "官网待查" : "";
    return lookup ? "来源未提供联系方式，可查官网" : "来源未提供联系方式";
  }
  if (!state || state === "unsearched") {
    if (recorded || held) return "";
    return state ? SCAN_STATES.unsearched : SCAN_STATES.unknown;
  }
  const text = SCAN_STATES[state] || SCAN_STATES.unknown;
  return summary?.scan_kind === "email_backfill" ? "邮箱补查 · " + text : text;
}

/** 列表优先展示搜索命中的值，再显示不同渠道。抽屉始终显示完整记录。 */
export function previewContacts(data: ContactPreview[], channel = "", q = "") {
  const term = q.trim().toLowerCase();
  const digits = term.replace(/\D/g, "");
  const matches = (item: ContactPreview) => term && (item.contact_ref.toLowerCase().includes(term)
    || (digits.length >= 4 && ["phone", "whatsapp"].includes(item.channel) && item.contact_ref.replace(/\D/g, "").includes(digits)));
  const priority = (item: ContactPreview) => {
    if (matches(item)) return 0;
    if (item.channel === channel || (channel === "social" && SOCIAL.includes(item.channel))) return 1;
    return 2;
  };
  const sorted = data.filter(c => c.contact_ref).sort((a,b) =>
    priority(a) - priority(b) || Number(b.selectable) - Number(a.selectable) ||
    Number(!!b.recommended) - Number(!!a.recommended) ||
    CONTACT_FILTERS.indexOf(a.channel) - CONTACT_FILTERS.indexOf(b.channel));
  const slots = new Map<string, ContactPreview>();
  for (const c of sorted) {
    const key = SOCIAL.includes(c.channel) ? "social" : c.channel;
    if (!slots.has(key)) slots.set(key, c);
    if (slots.size === 3) break;
  }
  return [...slots.values()];
}

export function shortAddress(contact: ContactPreview) {
  if (!SOCIAL.includes(contact.channel)) return contact.contact_ref;
  try {
    const url = new URL(contact.contact_ref);
    if (url.pathname === "/profile.php" && url.searchParams.get("id")) return url.searchParams.get("id");
    return url.pathname.replace(/^\/+|\/+$/g, "") || contact.contact_ref;
  } catch { return contact.contact_ref; }
}

export function parseSubset(value: string | null, batch?: string) {
  if (!value || !batch) return null;
  try {
    const subset = JSON.parse(value);
    if (subset.batch !== batch || !Array.isArray(subset.ids) || !subset.ids.length || subset.ids.length > 5000 ||
      !subset.ids.every((id: unknown) => typeof id === "string" && id.trim())) return null;
    return Array.from(new Set<string>(subset.ids));
  } catch { return null; }
}

export type Scope = "selected" | "filtered" | "all";
export function makeScope(selected: string[], filtered: string[], all: string[]) {
  const matched = new Set(filtered);
  const outside = selected.filter(id => !matched.has(id)).length;
  return { selected, filtered, all, outside };
}
export type SalesScope = ReturnType<typeof makeScope>;
export function fixedRange(start: SalesScope, choice: Scope | undefined, current: SalesScope) {
  if (!choice) return [];
  const ids = start[choice];
  if (ids.length > 5000 || ids.length !== current[choice].length) return [];
  const now = new Set(current[choice]);
  return ids.every(id => now.has(id)) ? ids : [];
}

export const TOUCH_FIELDS = ["touch_state", "touch_channel", "untouched_channel"] as const;
export type TouchFilters = Partial<Record<typeof TOUCH_FIELDS[number], string>>;
export function readTouchFilters(params: Pick<URLSearchParams, "get">): TouchFilters {
  const filters: TouchFilters = {};
  for (const key of TOUCH_FIELDS) {
    const value = params.get(key);
    if (value) filters[key] = value;
  }
  return filters;
}

// 自定义视图保留条件，不持久化搜索框中的联系值或某次选中的 ID。
export function viewParams(params: URLSearchParams) {
  const result = new URLSearchParams();
  for (const field of ["batch","type","ownerView","owner","sort","dir","missing","screen","channel","contact","follow",...TOUCH_FIELDS]) {
    const value = params.get(field);
    if (value) result.set(field,value);
  }
  return result.toString();
}
