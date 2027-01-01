import type { Contact } from "./communication";
import { contactRestriction } from "./contact-ranking";

type Issue = {
  title: string;
  action: "settings" | "contact" | "message" | "none";
};

export function canComposeMessage(contact: Contact | undefined, channel: string, leadSuppressed = false): boolean {
  return !!contact?.contact_ref?.trim() && contact.channel === channel && !contactRestriction(contact, leadSuppressed);
}

const missingScript = /^(尚未确认触达消息|请先起草消息|请先填写拨打话术)$/;

// 只合并相同提示。是否可以预览由服务端决定，不在网页上忽略任何阻断项。
export function displayIssues(issues: string[], channel: string): string[] {
  return [...new Set(issues.map(x => channel === "phone" && missingScript.test(x) ? "请先填写拨打话术" : x))];
}

export function nextSendIssue(issues: string[], channel?: string, contact?: Contact): Issue | undefined {
  if (!issues.length) return;
  const phone = channel === "phone";
  if (contact?.suppressed || issues.some(x => /拒收|抑制/.test(x))) {
    return {title:phone ? "该客户已拒收，请勿拨打" : "该客户已停止接收联系，不能发送",action:"none"};
  }
  if (contact?.contact_usable === "invalid" || issues.some(x => /联系方式(?:已标记)?无效/.test(x))) {
    return {title:phone ? "该号码已标记无效，请更换号码" : "联系方式无效，请重新选择",action:"contact"};
  }
  if (contact?.eligibility === "blocked" || issues.some(x => /禁止联系|不应联系/.test(x))) {
    return {title:phone ? "该号码已标记为不应联系，请勿拨打" : "该联系方式已标记为不应联系",action:"none"};
  }
  const problem = issues.find(x => /Thunderbird|手机邮件|手机 Gmail|手机助手|安装 Gmail|在途或待核对|负责人|客户或渠道不一致|其他渠道|其他联系人|消息版本|已有更新/.test(x));
  if (problem) return {title:problem,action:"none"};
  const gmail = issues.find(x => /Gmail|发件邮箱/.test(x));
  if (gmail) return {title:gmail,action:"settings"};
  if (issues.some(x => /尚未选择联系方式|缺少有效邮箱/.test(x))) {
    return {title:phone ? "请选择有效的电话号码" : "请选择一个有效的收件人",action:"contact"};
  }
  if (phone && issues.some(x => missingScript.test(x))) return {title:"请先填写拨打话术", action:"message"};
  if (issues.includes("请填写邮件主题")) return {title:"请填写邮件主题",action:"message"};
  if (issues.some(x => missingScript.test(x))) return {title:"请先填写消息正文",action:"message"};
  return {title:issues[0],action:"none"};
}
