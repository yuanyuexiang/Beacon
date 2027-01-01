import type { ConversationMessage } from "./conversations";

export const TODAY = [
  { value: "due", label: "今日跟进", hint: "含逾期提醒，北京时间" },
  { value: "unread", label: "未读消息", hint: "收到新回复或状态变更" },
  { value: "pending", label: "待确认", hint: "准备待办和待执行消息" },
  { value: "mobile", label: "手机异常", hint: "检查设备或改为人工" },
  { value: "unknown", label: "结果待核对", hint: "先核实结果，避免重发" },
  { value: "stale", label: "长期未回", hint: "发出满 7 天仍未收到回复" },
];
export const FOCUS = [...TODAY, {value:"waiting", label:"等待回复"}, {value:"failed", label:"执行异常"}];

export const QUICK_REPLIES = [
  {label:"询问菜单",value:"Could you share a link to your current menu, please?"},
  {label:"确认负责人",value:"Could you let me know who looks after menu updates at your restaurant?"},
  {label:"了解数量",value:"Thanks for getting in touch. How many printed menus would you need?"},
];

export function conversationBrief(messages: ConversationMessage[], suppressed: boolean) {
  if (!messages.length) return "";
  const replies=messages.filter(m => m.status==="reply").length;
  const sent=messages.filter(m => ["sent","sent_manual","sent_email","sent_social"].includes(m.status)).length;
  const submitted=messages.filter(m => m.status==="submitted").length;
  const last=messages.reduce((a,b)=>a.arrived_at>b.arrived_at ? a : b);
  const action=messages.some(m => m.status==="unknown") ? "先核对发送结果，避免重复联系"
    : suppressed || ["reject","unsubscribe","bounce"].includes(last.status) ? "请先检查联系限制，暂停触达"
    : last.status==="reply" ? "查看客户回复后再起草消息"
    : last.status==="submitted" ? "等待回复，避免重复联系"
    : ["needs_action","failed","blocked"].includes(last.status) ? "查看执行详情和失败原因"
    : ["pending","preview","opened"].includes(last.status) ? "核对待执行消息"
    : "查看最近记录和跟进提醒";
  const counts = [
    sent || !submitted ? `已发送 ${sent} 条` : "",
    submitted ? `已提交发送 ${submitted} 条` : "",
    `回复 ${replies} 条`,
  ];
  return [...counts.filter(Boolean), action].join(" · ");
}
