import { expect, it } from "vitest";
import { conversationBrief, TODAY } from "../src/lib/desk";
import type { ConversationMessage } from "../src/lib/conversations";
import { canTakeOver } from "../src/lib/mobile-channels";
import { etaLabel, usageLabel, type ListWorkflow } from "../src/lib/list-workflow";
import { leadNextAction } from "../src/lib/lead-list";

it("需要先核对结果的任务不能转人工或重新准备", () => {
  for (const status of ["unknown","sending","claimed","queued","submitted","request_submitted","sent","unavailable"]) expect(canTakeOver(status)).toBe(false);
  for (const status of ["failed","needs_action","cancelled"]) expect(canTakeOver(status)).toBe(true);
  expect(leadNextAction({contact_count:1,communication_progress:{status:"send_unknown"}}).target).toBe("tasks");
});
it("单独统计已提交发送，保留其他消息的发送和核对状态", () => {
  const submitted={status:"submitted",arrived_at:"2027-01-01"} as ConversationMessage;
  expect(conversationBrief([submitted],false)).toBe("已提交发送 1 条 · 回复 0 条 · 等待回复，避免重复联系");
  const mixed=[submitted,{...submitted,status:"sent"},{...submitted,status:"unknown"}];
  expect(conversationBrief(mixed,false)).toContain("已发送 1 条 · 已提交发送 1 条 · 回复 0 条 · 先核对发送结果");
});
it("按联系人汇总历史，结果未知优先于回复提示", () => {
  const messages=[{status:"reply",arrived_at:"2026-12-04"},{status:"sent",arrived_at:"2026-12-01"}] as ConversationMessage[];
  expect(conversationBrief(messages,false)).toContain("已发送 1 条 · 回复 1 条 · 查看客户回复");
  expect(conversationBrief(messages,true)).toContain("暂停触达");
  expect(conversationBrief([...messages,{status:"unknown"} as ConversationMessage],false)).toContain("避免重复");
  expect(new Set(TODAY.map(t=>t.value)).size).toBe(6);
});
it("仅在有处理速度样本时展示预计时间，区分缺失用量", () => {
  const run:ListWorkflow={id:"a",batch_id:"b",kind:"enrich",steps:["contacts"],params:{},error:null,status:"pending",step:0,results:[{eta_seconds:65}]};
  expect(etaLabel(run)).toContain("2 分钟");
  expect(etaLabel({...run,status:"completed"})).toBe("");
  expect(etaLabel({...run,results:[]})).toBe("");
  expect(usageLabel({calls:2,failed:1,reported:0,tokens:0})).toContain("未返回用量");
});
