import { describe, expect, it } from "vitest";
import type { Contact } from "../src/lib/communication";
import { displayIssues, nextSendIssue, shouldRecheckNumber } from "../src/lib/sendflow";

describe("send issue guidance", () => {
  it("shows only the most important action", () => {
    expect(nextSendIssue(["文案缺失", "Gmail 发送已暂停"] )?.action).toBe("settings");
    expect(nextSendIssue(["Gmail 发送已暂停", "客户已拒收"])?.action).toBe("none");
  });
  it("routes missing recipient and evidence to different controls", () => {
    expect(nextSendIssue(["尚未选择联系方式"])?.action).toBe("contact");
    expect(nextSendIssue(["尚缺联系依据"])?.action).toBe("basis");
    expect(nextSendIssue(["缺少该联系方式属于目标门店的原文证据"])?.action).toBe("ownership");
    expect(nextSendIssue([])).toBeUndefined();
  });
});

describe("电话拨打准备", () => {
  const expired = "自动准入证据已过期，请重新核验";
  const due = "渠道准入复核已到期";
  const missing = "尚未记录本渠道的联系依据";
  const original = [expired, missing, due, "尚未确认触达消息"];
  const contact: Contact = {
    id: "phone1", channel: "phone", contact_ref: "+447700900123", contact_source: "website",
    contact_usable: "valid", eligibility: "unknown", suppressed: false,
    auto_admission: { status: "unknown", method: "ai_rules", reason: expired, needs_refresh: true },
  };

  it("兼容历史四条提示，保留当前要做的核对和话术", () => {
    const details = displayIssues([...original, missing], "phone");
    expect(details).toEqual([expired, missing, "请先填写拨打话术"]);
    expect(nextSendIssue(details, "phone", contact)).toMatchObject({action: "basis", description: expect.stringMatching(/TPS.*CTPS/)});
    expect(nextSendIssue(["请先填写拨打话术"], "phone", contact)?.action).toBe("message");
    expect(displayIssues(["尚未确认触达消息"], "email")).toEqual(["尚未确认触达消息"]);
  });

  it("只在指定号码的自动证据到期后尝试复核", () => {
    expect(shouldRecheckNumber(contact, original)).toBe(true);
    expect(shouldRecheckNumber({...contact, channel: "whatsapp"}, ["自动准入已到期，请重新核验"])).toBe(true);
    expect(shouldRecheckNumber(undefined, original)).toBe(false);
    expect(shouldRecheckNumber(contact, [due, missing])).toBe(false);
    for (const change of [
      {channel: "email"}, {suppressed: true}, {eligibility: "blocked"}, {eligibility: "allowed"},
      {contact_usable: "invalid"}, {recommendation: {method: "manual", recommendation: "review"}},
      {contact_conditions: {status: "unknown", missing: [missing], record: {purpose: "business_marketing"}}},
      {auto_admission: null}, {auto_admission: {...contact.auto_admission!, method: "manual"}},
      {auto_admission: {...contact.auto_admission!, needs_refresh: false}},
    ]) expect(shouldRecheckNumber({...contact, ...change}, original)).toBe(false);
  });

  it("拒收、禁止联系和失效号码优先于补充依据", () => {
    for (const error of ["客户或联系方式已被抑制，不能触达", "该电话号码已禁止联系"]) {
      expect(nextSendIssue([...original, error], "phone", contact)?.action).toBe("none");
      expect(shouldRecheckNumber(contact, [...original, error])).toBe(false);
    }
    expect(nextSendIssue(original, "phone", {...contact, suppressed: true})?.title).toContain("请勿拨打");
    expect(nextSendIssue(original, "phone", {...contact, contact_usable: "invalid"})?.action).toBe("contact");
  });

  it("人工筛查到期保留具体原因，客户请求单独引导", () => {
    const invalid = "CTPS 筛查日期无效或已过期";
    expect(displayIssues([due, invalid], "phone")).toEqual([invalid]);
    expect(nextSendIssue([invalid], "phone")?.title).toContain("复核");
    expect(nextSendIssue([due], "phone")?.title).toContain("复核");
    const reply = {...contact, contact_conditions: {status: "unknown", missing: [], record: {purpose: "requested_reply"}}};
    expect(nextSendIssue([due], "phone", reply)?.title).toContain("回电请求");
    expect(nextSendIssue(["客户请求依据仅适用于已核对的回复消息"], "phone")?.description).toContain("本次话术");
    expect(nextSendIssue([due], "whatsapp", reply)?.title).toContain("回复范围");
    expect(nextSendIssue([missing], "whatsapp")?.title).toContain("WhatsApp");
    expect(nextSendIssue(["缺少该联系方式属于目标门店的原文证据"], "email")?.action).toBe("ownership");
  });
});
