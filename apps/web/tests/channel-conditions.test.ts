import dayjs from "dayjs";
import { describe, expect, it } from "vitest";
import {
  type Requirement, evidenceDateIssue, restoreReview, reviewPayload, screeningDeadline,
} from "../src/lib/channel-conditions";

const requirements = (...keys: string[]): Requirement[] => keys.map(key => ({ key, label: key, hint: "" }));
const screening = requirements("tps", "ctps");
const checked = dayjs("2026-10-19T12:00:00Z");
const deadline = dayjs("2026-11-16T12:00:00Z");
const now = dayjs("2026-10-23T12:00:00Z").valueOf();

it("旧联系方式没有核验记录时保留明确禁联，不代填客户同意", () => {
  expect(restoreReview(null, "blocked").decision).toBe("blocked");
  expect(restoreReview(null, "allowed").decision).toBe("unknown");
  expect(restoreReview(null, "unknown").evidence).toEqual({});
});

describe("电话联系依据", () => {
  it("按证据键恢复、提交，无论记录顺序或缺少哪一项", () => {
    const form = restoreReview({
      decision: "unknown", note: "电话用途待核实",
      evidence: [
        { key: "ctps", source: "CTPS-01", result: "specific_consent" },
        { key: "tps", source: "TPS-02", result: "clear", checked_at: checked.toISOString() },
      ],
    });
    expect(form.evidence.tps.source).toBe("TPS-02");
    expect(form.evidence.ctps.source).toBe("CTPS-01");
    expect(reviewPayload(form, screening, false).evidence).toMatchObject([
      { key: "tps", source: "TPS-02", result: "clear", checked_at: checked.toISOString() },
      { key: "ctps", source: "CTPS-01", result: "specific_consent" },
    ]);
    delete form.evidence.tps;
    expect(reviewPayload(form, screening, false).evidence.map(e => e.key)).toEqual(["ctps"]);
  });

  it("待补充时不会把默认值当成同意，也不会代填核对日期或代为确认", () => {
    const form = restoreReview({
      decision: "unknown", note: "缺少查询结果",
      evidence: [{ key: "tps", source: "TPS-01", result: "verified" }],
    });
    expect(form.evidence.tps.result).toBeUndefined();
    const payload = reviewPayload(form, screening, true);
    expect(payload.confirmed).toBe(false);
    expect(JSON.parse(JSON.stringify(payload.evidence))).toEqual([{ key: "tps", source: "TPS-01" }]);
    form.decision = "allowed";
    expect(reviewPayload(form, screening, false).confirmed).toBe(false);
  });

  it("切换回电请求仅提交当前回复依据，保留其他用途的未保存输入", () => {
    const form = restoreReview({
      purpose: "requested_reply", decision: "allowed", note: "客户要求回电", content_id: "message1",
      evidence: [{ key: "inbound_request", detail: "客户请求就指定报价回电" }],
    });
    form.evidence.ctps = { source: "CTPS-01" };
    form.notes.business_marketing = "主动联系门店";
    const reply = reviewPayload(form, requirements("inbound_request"), true);
    expect(reply).toMatchObject({
      purpose: "requested_reply", content_id: "message1", confirmed: true, note: "客户要求回电",
      evidence: [{ key: "inbound_request", detail: "客户请求就指定报价回电" }],
    });
    form.purpose = "business_marketing";
    const outbound = reviewPayload(form, screening, false);
    expect(outbound).toMatchObject({ content_id: null, note: "主动联系门店", evidence: [{ key: "ctps" }] });
    expect(form.evidence.inbound_request.detail).toBe("客户请求就指定报价回电");
  });

  it("未登记按 28 × 24 小时算上限，有效同意按自身到期时间核对", () => {
    const entry = { checked_at: checked, expires_at: deadline, result: "clear" as const };
    expect(screeningDeadline(entry)?.toISOString()).toEqual(deadline.toISOString());
    expect(evidenceDateIssue(entry, now)).toBeUndefined();
    expect(evidenceDateIssue({ ...entry, expires_at: deadline.add(1, "second") }, now)).toContain("28 天");
    expect(evidenceDateIssue(entry, deadline.valueOf())).toContain("重新查询");
    const consent = { ...entry, expires_at: deadline.add(7, "day"), result: "specific_consent" as const };
    expect(screeningDeadline(consent)).toBeUndefined();
    expect(evidenceDateIssue(consent, deadline.valueOf())).toBeUndefined();
    expect(evidenceDateIssue(consent, consent.expires_at.valueOf())).toContain("已到期");
    expect(evidenceDateIssue({ ...entry, checked_at: deadline }, now)).toContain("晚于现在");
    expect(evidenceDateIssue({ ...entry, expires_at: checked }, now)).toContain("晚于实际核对");
  });

  it("其他渠道仍按原协议保存核对结果", () => {
    const form = restoreReview({
      decision: "allowed", note: "客户明确同意本次联系",
      evidence: [{ key: "opt_in", source: "申请记录", detail: "客户要求通过 WhatsApp 联系" }],
    });
    expect(reviewPayload(form, requirements("opt_in"), true)).toMatchObject({
      decision: "allowed", confirmed: true, purpose: "business_marketing", content_id: null,
      evidence: [{ key: "opt_in", source: "申请记录", result: "verified" }],
    });
  });
});
