import dayjs, { type Dayjs } from "dayjs";

type Purpose = "business_marketing" | "requested_reply";
type Decision = "unknown" | "allowed" | "blocked";
type ScreeningResult = "clear" | "specific_consent";
export type Requirement = { key: string; label: string; hint: string };
type Evidence = {
  key: string;
  source?: string;
  detail?: string;
  checked_at?: string | null;
  expires_at?: string | null;
  result?: ScreeningResult | "verified";
};
export type Conditions = {
  requirements: Requirement[];
  reply_requirements: Requirement[];
  record?: {
    purpose?: Purpose;
    content_id?: string | null;
    decision: Decision;
    note: string;
    evidence: Evidence[];
  } | null;
  missing: string[];
  execution: string;
  legacy: boolean;
};
export type EvidenceInput = {
  source?: string;
  detail?: string;
  checked_at?: Dayjs | null;
  expires_at?: Dayjs | null;
  result?: ScreeningResult;
};
export type ReviewInput = {
  purpose: Purpose;
  decision: Decision;
  content_id?: string;
  notes: Partial<Record<Purpose, string>>;
  evidence: Record<string, EvidenceInput>;
};

export function screening(key: string) {
  return key === "tps" || key === "ctps";
}

export function restoreReview(record: Conditions["record"], eligibility?: string): ReviewInput {
  const purpose = record?.purpose || "business_marketing";
  const evidence: ReviewInput["evidence"] = {};
  for (const e of record?.evidence || []) {
    evidence[e.key] = {
      source: e.source,
      detail: e.detail,
      checked_at: e.checked_at ? dayjs(e.checked_at) : undefined,
      expires_at: e.expires_at ? dayjs(e.expires_at) : undefined,
      // 旧记录或待补充项的默认 verified 不代表实际查询过名单。
      result: screening(e.key) && (e.result === "clear" || e.result === "specific_consent") ? e.result : undefined,
    };
  }
  return {
    purpose,
    // 旧版禁联可能仅存在于联系方式上。编辑其他资料时保留禁联，也不据此代填允许。
    decision: eligibility === "blocked" ? "blocked" : record?.decision || "unknown",
    content_id: record?.content_id || undefined,
    notes: { [purpose]: record?.note || "" },
    evidence,
  };
}

export function reviewPayload(values: ReviewInput, requirements: Requirement[], confirmed: boolean) {
  const evidence: Evidence[] = [];
  for (const { key } of requirements) {
    const entry = values.evidence?.[key];
    if (!entry || !(entry.source || entry.detail || entry.result || entry.checked_at || entry.expires_at)) continue;
    evidence.push({
      key,
      source: entry.source?.trim(),
      detail: entry.detail?.trim(),
      checked_at: entry.checked_at?.toISOString(),
      expires_at: entry.expires_at?.toISOString(),
      result: screening(key) ? entry.result : "verified",
    });
  }
  return {
    purpose: values.purpose,
    content_id: values.purpose === "requested_reply" ? values.content_id : null,
    decision: values.decision,
    note: values.notes[values.purpose]?.trim(),
    confirmed: values.decision === "allowed" && confirmed,
    evidence,
  };
}

// 与 API 一致，以 28 × 24 小时计算，跨夏令时也不增加筛查有效期。
export function screeningDeadline(entry?: EvidenceInput) {
  if (entry?.result === "clear" && entry.checked_at) return entry.checked_at.add(28 * 24, "hour");
}

export function evidenceDateIssue(entry?: EvidenceInput, now = Date.now()) {
  if (!entry) return;
  const { checked_at: checked, expires_at: expires } = entry;
  if (checked && checked.valueOf() > now) return "实际核对时间不能晚于现在";
  if (expires && checked && !expires.isAfter(checked)) return "到期时间须晚于实际核对时间";
  const deadline = screeningDeadline(entry);
  if (deadline && deadline.valueOf() <= now) return "筛查已满 28 天，请重新查询并记录实际结果";
  if (expires && expires.valueOf() <= now) return "该项依据已到期，请重新核对";
  if (deadline && expires?.isAfter(deadline)) return "未登记结果的有效期不能超过 28 天";
}
