export const DIRECTORY_TYPES = [
  { value: 1, label: "餐厅、咖啡馆、食堂", short: "餐厅" },
  { value: 7844, label: "外卖店、三明治店", short: "外卖店" },
  { value: 7843, label: "酒吧、Pub、夜店", short: "酒吧" },
];
export const DIRECTORY_VIEWS = [
  { value: "current", label: "当前名录" },
  { value: "added", label: "后续新增发现" },
  { value: "changed", label: "有变更记录" },
  { value: "missing", label: "本次未发现" },
  { value: "all", label: "全部历史记录" },
] as const;
export const DIRECTORY_LIMIT = 5000;
export type DirectoryFilter = {
  authority_id: number;
  business_type_id?: number;
  view: (typeof DIRECTORY_VIEWS)[number]["value"];
  q: string;
};
export type JoinScope = DirectoryFilter & (
  | { scope: "selected"; fhrsids: number[] }
  | { scope: "filtered" }
);
export type JoinTarget = {
  mode: "create" | "append";
  batch_key: string;
  assigned_to: string | null;
  lookup: boolean;
};
export type JoinPreview = {
  token: string;
  total: number;
  selected: number;
  created: number;
  linked: number;
  already_in_list: number;
  skipped: number;
  skipped_reason: string | null;
  unassigned: number;
  owner_counts: Record<string, number>;
  existing_lead_ids: string[];
};
export type DirectoryBatch = { batch_key: string; candidate_count: number | null };

/** 仅当前筛选下允许跨页勾选。通过主按钮的范围文字和二次预览确认使用整个筛选结果。 */
export function joinScope(filter: DirectoryFilter, selected: number[]): JoinScope {
  const fhrsids = [...new Set(selected)];
  return fhrsids.length ? { ...filter, scope: "selected", fhrsids } : { ...filter, scope: "filtered" };
}

export function suggestedBatchName(region: string, type: number | undefined, now: Date, existing: DirectoryBatch[]) {
  const category = DIRECTORY_TYPES.find((t) => t.value === type)?.short;
  const base = [region.replace(/[\\/?#]/g, "-").trim().slice(0, 39), category, `${now.getMonth() + 1} 月 ${now.getDate()} 日`]
    .filter(Boolean).join(" · ");
  const keys = new Set(existing.map((b) => b.batch_key));
  let name = base;
  for (let i = 2; keys.has(name); i++) name = `${base} (${i})`;
  return name;
}

export function batchNameError(key: string) {
  if (!key.trim()) return "请填写名单名称";
  if (key.trim().length > 64) return "名单名称最多 64 个字符";
  if (/^[.]{1,2}$/.test(key.trim()) || /[\\/?#]/.test(key) || [...key].some((c) => c.charCodeAt(0) < 32)) {
    return "请更换名称，避免使用斜杠、问号、井号或单独的点号";
  }
}

export function salesListUrl(batch: string, subset?: string) {
  const params = new URLSearchParams({ batch });
  if (subset) params.set("subset", subset);
  return `/leads?${params}`;
}
