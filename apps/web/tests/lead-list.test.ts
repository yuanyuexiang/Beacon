import { expect, it } from "vitest";
import { leadNextAction, leadPriority } from "../src/lib/lead-list";

it("沟通状态优先于资料缺项，抑制和回复不能退回准备", () => {
  expect(leadNextAction({ contact_count: 0, communication_progress: { status: "suppressed" } })).toEqual({ text: "停止触达", target: "tasks" });
  expect(leadNextAction({ contact_count: 0, communication_progress: { status: "replied" } }).text).toBe("处理客户回复");
});
it("准备中按已选择的数据提示操作，不宣称可以发送", () => {
  expect(leadNextAction({ contact_count: 0 }).target).toBe("contacts");
  expect(leadNextAction({ contact_count: 1, communication_progress: { status: "preparing", contact_selected: false } }).text).toBe("选择联系方式");
  expect(leadNextAction({ contact_count: 1, communication_progress: { status: "preparing", contact_selected: true, content_selected: false } }).text).toBe("填写消息并预览");
  expect(leadNextAction({ contact_count: 1, communication_progress: { status: "preparing", contact_selected: true, content_selected: true } }).text).toBe("继续准备消息");
});
it("没有菜单也能准备询问，已有分析指向核对", () => {
  expect(leadNextAction({ contact_count: 1, list_summary: { menu_status: "missing", channels: ["email"] } }).target).toBe("prepare");
  expect(leadNextAction({ contact_count: 1, list_summary: { menu_status: "needs_review", channels: [] } }).target).toBe("detail");
});

it("工作优先级先回复，拒收最后，不推断购买概率", () => {
  expect(leadPriority({ contact_count: 0, communication_progress: { status: "replied" } }).rank).toBeLessThan(leadPriority({ contact_count: 1 }).rank);
  expect(leadPriority({ contact_count: 10, communication_progress: { status: "suppressed" } }).rank).toBe(9);
});

it("有跟进待办时先查看会话，异常和待核对优先于提醒", () => {
  const row = (status: string) => ({ contact_count: 1, communication_progress: {
    status, touched_channels: ["email"], unanswered_days: 5, unanswered_over_3d: true,
  } });
  expect(leadNextAction(row("follow_due"))).toEqual({ text: "继续跟进", target: "tasks" });
  expect(leadNextAction(row("send_unknown")).text).toBe("核对发送结果");
  expect(leadNextAction(row("suppressed")).text).toBe("停止触达");
  expect(leadPriority(row("follow_due")).rank).toBeLessThan(leadPriority(row("waiting_reply")).rank);
  expect(leadPriority(row("phone_action")).rank).toBeLessThan(leadPriority(row("follow_due")).rank);
});
