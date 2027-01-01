import { describe, expect, it } from "vitest";
import { CHANNELS, type Contact } from "../src/lib/communication";
import { contactRestriction } from "../src/lib/contact-ranking";
import { canComposeMessage, displayIssues, nextSendIssue } from "../src/lib/sendflow";

const contact: Contact = {
  id: "phone1", channel: "phone", contact_ref: "+447700900123", contact_source: "website",
  contact_usable: "unknown", eligibility: "unknown", suppressed: false,
};
const expired = "自动准入证据已过期，请重新核验";
const due = "渠道准入复核已到期";
const missing = "尚未记录本渠道的联系依据";

describe("逐条准备触达", () => {
  it.each(CHANNELS)("有 $label 联系方式时，未核验、过期和仅有历史回复记录不要求补录", ({value: channel}) => {
    const row = {
      ...contact, channel,
      auto_admission: { status: "unknown", method: "ai_rules", reason: expired, needs_refresh: true },
      review_due_at: "2020-01-01T00:00:00Z",
      contact_conditions: {status: "unknown", missing: [missing], record: {purpose: "requested_reply"}},
      recommendation: {recommendation: "review"},
    };
    expect(canComposeMessage(row, channel)).toBe(true);
    expect(nextSendIssue([], channel, row)).toBeUndefined();
  });

  it("手写首条消息要选中实际联系方式，且与当前渠道一致", () => {
    expect(canComposeMessage(contact, "phone")).toBe(true);
    expect(canComposeMessage(contact, "email")).toBe(false);
    expect(canComposeMessage(undefined, "phone")).toBe(false);
    expect(canComposeMessage({...contact, contact_ref:" "}, "phone")).toBe(false);
    expect(canComposeMessage({...contact, eligibility:"blocked"}, "phone")).toBe(false);
    expect(canComposeMessage({...contact, contact_usable:"invalid"}, "phone")).toBe(false);
    expect(canComposeMessage(contact, "phone", true)).toBe(false);
  });

  it("保留拒收、禁联和无效状态，不会因历史核验通过而放开", () => {
    const reviewed = {...contact, eligibility:"allowed"};
    expect(contactRestriction(reviewed, true)).toBe("已拒收");
    expect(contactRestriction({...reviewed, suppressed:true})).toBe("已拒收");
    expect(contactRestriction({...contact, eligibility:"blocked"})).toBe("不应联系");
    expect(contactRestriction({...reviewed, contact_usable:"invalid"})).toBe("已标记无效");
    const issue = ["请先填写拨打话术"];
    expect(nextSendIssue(issue, "phone", {...contact, suppressed:true})?.title).toContain("请勿拨打");
    expect(nextSendIssue(issue, "phone", {...contact, eligibility:"blocked"})?.title).toContain("请勿拨打");
    expect(nextSendIssue(issue, "phone", {...contact, contact_usable:"invalid"})?.action).toBe("contact");
    expect(nextSendIssue(["客户或联系方式已被抑制，不能触达"], "whatsapp")?.action).toBe("none");
    expect(nextSendIssue(["该电话号码已禁止联系"], "phone")?.title).toContain("请勿拨打");
  });

  it("旧后端若仍返回准入问题，原样显示且不引导补录或调用 AI", () => {
    const legacy = ["渠道准入尚未允许，请运行 AI 自动准入或补充证据", missing, expired, due];
    expect(displayIssues([...legacy, missing], "whatsapp")).toEqual(legacy);
    expect(nextSendIssue(legacy, "whatsapp")).toEqual({title: legacy[0], action: "none"});
    expect(nextSendIssue([expired], "phone", contact)).toEqual({title: expired, action: "none"});
    expect(nextSendIssue(["缺少该联系方式属于目标门店的原文证据"], "email")?.action).toBe("none");
  });

  it("引导补全实际收件人、正文、邮件主题或拨打话术", () => {
    expect(nextSendIssue(["尚未选择联系方式"])?.action).toBe("contact");
    expect(nextSendIssue(["缺少有效邮箱、电话或该平台的 HTTPS 主页链接"], "phone")?.action).toBe("contact");
    expect(nextSendIssue(["尚未确认触达消息"], "whatsapp")?.title).toBe("请先填写消息正文");
    expect(nextSendIssue(["请填写邮件主题"], "email")?.title).toBe("请填写邮件主题");
    const script = displayIssues(["尚未确认触达消息", "请先填写拨打话术"], "phone");
    expect(script).toEqual(["请先填写拨打话术"]);
    expect(nextSendIssue(script, "phone", contact)?.action).toBe("message");
  });

  it("真实的权限、消息版本、执行设备与重复发送问题优先展示", () => {
    for (const problem of [
      "负责人已停用或无业务权限，请重新分配", "已有更新的消息，请选择最新版本",
      "联系方式与客户或渠道不一致", "消息面向其他渠道或联系人，请为当前收件人重新起草",
      "未安装 Thunderbird", "手机邮件应用已变更，请重新预览", "手机助手已断开", "请为手机 Gmail 选择本人绑定的设备", "已有相同的在途或待核对邮件，请先核实原邮件",
    ]) expect(nextSendIssue(["请先起草消息", problem])).toEqual({title:problem,action:"none"});
    expect(nextSendIssue(["文案缺失", "Gmail 发送已暂停"])?.action).toBe("settings");
    expect(nextSendIssue(["Gmail 发送已暂停", "客户已拒收"])?.action).toBe("none");
  });
});
