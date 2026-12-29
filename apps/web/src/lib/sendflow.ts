import type { Contact } from "./communication";

type Issue = {
  title: string;
  action: "settings" | "contact" | "basis" | "message" | "ownership" | "none";
  description?: string;
};

const expiredAuto = /自动准入(?:证据)?已(?:过期|到期)/;
const missingScript = /尚未确认触达消息|请先起草消息|请先填写拨打话术/;
const phoneEvidence = /TPS|CTPS|联系依据|联系条件|客户请求|同意|准入|证据|复核已到期/;

// 同一次预览可能同时返回自动证据时间、准入截止时间和具体筛查时间。
export function displayIssues(issues: string[], channel: string): string[] {
  const specificExpiry = issues.some(x => expiredAuto.test(x) || /日期无效或已过期|超出系统 28 天/.test(x));
  const details = issues.filter(x => !(specificExpiry && x === "渠道准入复核已到期"));
  return [...new Set(details.map(x => channel === "phone" && missingScript.test(x) ? "请先填写拨打话术" : x))];
}

export function shouldRecheckNumber(contact: Contact | undefined, issues: string[]): boolean {
  if (!contact || !["phone", "whatsapp"].includes(contact.channel)) return false;
  const auto = contact.auto_admission;
  return !!auto?.needs_refresh && auto.method !== "manual" && contact.eligibility === "unknown"
    && !contact.suppressed && contact.contact_usable !== "invalid" && !contact.contact_conditions?.record
    && contact.recommendation?.method !== "manual" && issues.some(x => expiredAuto.test(x))
    && !issues.some(x => /拒收|抑制|禁止联系|联系方式无效|负责人已停用|不属于|联系方式与客户或渠道不一致|缺少有效邮箱/.test(x));
}

export function nextSendIssue(issues: string[], channel?: string, contact?: Contact): Issue | undefined {
  if (!issues.length) return;
  const phone = channel === "phone";
  if (contact?.suppressed || issues.some(x => /拒收|抑制/.test(x))) {
    return {title:phone ? "该客户已拒收，请勿拨打" : "该客户已停止接收联系，不能发送",action:"none"};
  }
  if (contact?.contact_usable === "invalid" || issues.includes("联系方式无效")) {
    return {title:phone ? "该号码已标记无效，请更换号码" : "联系方式无效，请重新选择",action:"contact"};
  }
  if (contact?.eligibility === "blocked" || issues.some(x => x.includes("禁止联系"))) {
    return {title:phone ? "该号码已标记为不应联系，请勿拨打" : "该联系方式已标记为不应联系",action:"none"};
  }
  const phoneIssue = issues.find(x => /手机 Gmail|手机助手|安装 Gmail|联系方式归属需核对|在途或待核对/.test(x));
  if (phoneIssue) return {title:phoneIssue,action:"none"};
  if (issues.some(x => /Gmail|发件邮箱/.test(x))) return {title:issues.find(x => /Gmail|发件邮箱/.test(x))!,action:"settings"};
  if (issues.some(x => /尚未选择联系方式|缺少有效邮箱/.test(x))) return {title:phone ? "请选择有效的电话号码" : "请选择一个有效的收件人",action:"contact"};
  if (phone) {
    const problem = issues.find(x => /负责人|客户或渠道不一致|其他渠道|其他联系人|消息版本|已有更新/.test(x));
    if (problem) return { title: problem, action: "none" };
    if (issues.some(x => phoneEvidence.test(x))) {
      const reply = contact?.contact_conditions?.record?.purpose === "requested_reply" || issues.some(x => x.includes("客户请求"));
      if (reply) return { title: "请核对客户的回电请求", description: "记录客户请求的来源、时间及回电范围，并关联本次话术。", action: "basis" };
      if (issues.some(x => /日期无效或已过期|超出系统 28 天/.test(x)) ||
          (issues.includes("渠道准入复核已到期") && !issues.some(x => expiredAuto.test(x)))) {
        return { title: "电话联系依据需要复核", description: "请重新核对已到期或日期无效的项目，填写实际结果和新的复核时间。", action: "basis" };
      }
      return { title: "请先核对电话联系依据", description: "主动联系前，请分别记录 TPS 和 CTPS 筛查结果，或针对本方的有效来电同意。", action: "basis" };
    }
    if (issues.some(x => missingScript.test(x))) return {title:"请先填写拨打话术", action:"message"};
  }
  if (channel === "whatsapp" && issues.some(x => /客户请求|opt-in|同意记录|联系依据|准入|已过期/.test(x))) {
    if (contact?.contact_conditions?.record?.purpose === "requested_reply" || issues.some(x => x.includes("客户请求"))) {
      return {title: "请核对客户请求与本次 WhatsApp 回复范围", action: "basis"};
    }
    return {title: "请核对 WhatsApp 联系依据", description: "主动联系需要该客户同意接收本方消息的记录。", action: "basis"};
  }
  if (issues.some(x => /属于目标门店|归属证据/.test(x))) return {title:"尚未确认这个联系方式属于该门店，请补查来源或人工核对",action:"ownership"};
  if (issues.some(x => /日期无效或已过期|复核已到期/.test(x))) return {title:"请更新本次联系依据和有效期", action:"basis"};
  if (issues.some(x => /无效|不一致|变化|更新版本/.test(x))) return {title:"信息已变化，请核对最新联系人和消息",action:"none"};
  if (issues.some(x => /准入|依据|证据|订户|职务|邮箱|同意|TPS|CTPS/.test(x))) return {title:"暂时无法确认本次联系依据，请补充确认",action:"basis"};
  if (issues.some(x => /消息|文案|主题/.test(x))) return {title:"请补齐主题和消息内容",action:"message"};
  return {title:issues[0],action:"none"};
}
