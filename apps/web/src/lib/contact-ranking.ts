export type ContactAssessment = { method?: string; confirmed_by?: string; confirmed_at?: string; recommendation: string; affiliation?: string; owner?: string; purpose?: string; reason?: string; citations?: { quote: string; url?: string }[] };
export const CONTACT_RANK_LABELS: Record<string, string> = { recommended: "优先推荐", backup: "备选", not_recommended: "不推荐", review: "待确认" };
export const CONTACT_PURPOSE: Record<string, string> = { business: "商务／采购／经营", general: "门店通用联系", booking: "预订专用", media: "媒体", recruitment: "招聘", complaints: "投诉", support: "技术支持", other: "其他用途", unknown: "用途不明" };
export const contactRank = (assessment?: ContactAssessment | null) => ({ recommended: 0, backup: 1, review: 2, not_recommended: 3 }[assessment?.recommendation || "review"] ?? 2);

type RankedContact = { channel: string; assessment?: ContactAssessment; recommendation?: ContactAssessment | null };
const rating = (item: RankedContact) => item.assessment ?? item.recommendation;

// 已记录项和查找候选使用同一套展示规则，筛选不改变推荐结果或渠道准入。
export function contactView<T extends RankedContact>(items: T[], onlyRecommended = false) {
  const sorted = [...items].sort((a, b) => contactRank(rating(a)) - contactRank(rating(b)));
  const recommended = sorted.filter(item => rating(item)?.recommendation === "recommended");
  const canFilter = recommended.length > 0 && recommended.length < sorted.length;
  const filtered = canFilter && onlyRecommended;
  const rows = filtered ? recommended : sorted;
  const emails = (list: T[]) => list.filter(item => item.channel === "email").length;
  return {
    rows, canFilter, filtered, recommendedCount: recommended.length,
    emailCount: emails(sorted), visibleEmails: emails(rows),
  };
}

type Candidate = { assessment?: ContactAssessment; recorded: boolean; suppressed: boolean };
export const canRecord = (candidate: Candidate) => !candidate.recorded && !candidate.suppressed;
export const initiallyPicked = (candidate: Candidate) =>
  canRecord(candidate) && candidate.assessment?.recommendation === "recommended";

export type AutoAdmission = { status: string; reason: string; missing?: string[]; method?: string; needs_refresh?: boolean; rule_version?: string; rule_source?: string; subscriber_evidence?: { reason?: string; citations?: { quote: string; url?: string }[] } | null };
