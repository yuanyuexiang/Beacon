import { describe, expect, it, vi } from "vitest";
import { ListWorkflow, sourceContactSummary, workflowSummary, workflowUnfinished, getAllBatchLeads, workflowBlocksActions, contactFailureLabel, enrichmentRequest, WORKFLOW_TITLES } from "../src/lib/list-workflow";

import { api } from "../src/lib/api";
vi.mock("../src/lib/api", () => ({ api: vi.fn() }));

describe("补查缺失邮箱", () => {
  it("所有阶段固定已选范围，禁止空选择退化为整批调用", () => {
    const ids = ["store1", "store2"];
    expect(enrichmentRequest("email_backfill", ids)).toEqual({ kind: "enrich", phase: "email_backfill", lead_ids: ids });
    for (const phase of ["sync","review","email_backfill"] as const) {
      expect(() => enrichmentRequest(phase, [])).toThrow("明确选择");
      expect(() => enrichmentRequest(phase, Array(5001).fill("store"))).toThrow("5000");
    }
    expect(enrichmentRequest("sync", ids)).toEqual({ kind: "enrich", phase: "sync", lead_ids: ids });
    expect(enrichmentRequest("review", ids)).toEqual({ kind: "enrich", phase: "review", lead_ids: ids });
  });
  it("区分门店范围、安排数、运行时跳过数和实际新增邮箱数", () => {
    const totals = {
      total: 10, skipped: 1, stores_added: 2, emails_added: 3, with_email: 4,
      read_complete: 4, read_partial: 1, read_failed: 1, pending: 2, running: 1,
    };
    const summary = workflowSummary("email_backfill", { scope_count: 30, totals });
    expect(WORKFLOW_TITLES.email_backfill).toBe("补查缺失邮箱");
    expect(summary).toContain("范围 30 家，安排扫描 10 家");
    expect(summary).toContain("新增 3 个邮箱，涉及 2 家门店");
    expect(summary).toContain("执行时跳过 1 家，待处理 3 家");
    expect(summary).toContain("部分读取 1 家");
    expect(summary).toContain("读取失败 1 家");
    expect(summary).not.toContain("AI");
  });
  it("区分尚无结果、无符合条件门店和扫描后未新增邮箱", () => {
    expect(workflowSummary("email_backfill")).toBeUndefined();
    expect(workflowSummary("email_backfill", { scope_count: 4, totals: { total: 0 } }))
      .toBe("范围 4 家，没有符合补查条件的门店");
    expect(workflowSummary("email_backfill", { scope_count: 4, totals: { total: 2, emails_added: 0, stores_added: 0 } }))
      .toContain("新增 0 个邮箱，涉及 0 家门店");
  });
});

describe("名单进度展示", () => {
  it("同步区分来源联系方式新增项数和待核对号码，历史缺少指标时不显示零", () => {
    const match = { matched: 3, leads: 4, website_set: 2, phone_found: 3 };
    expect(workflowSummary("overture", { ...match, email_found: 2 })).toContain("有邮箱 2 家");
    expect(workflowSummary("overture", match)).not.toContain("有邮箱");
    const stats = { synced: 1, source_contacts_created: 3, source_phones_held: 2 };
    expect(workflowSummary("google_sync", stats)).toContain("新增联系方式 3 项，2 个号码待核对");
    expect(sourceContactSummary({ source_contacts_created: 0, source_phones_held: 0 })).toBe("新增联系方式 0 项");
    expect(sourceContactSummary({ source_phones_held: 1 })).toBe("1 个号码待核对");
    expect(sourceContactSummary({ synced: 100 })).toBe("");
    expect(sourceContactSummary()).toBe("");
    expect(workflowSummary("google_sync", { synced: 1 })).not.toContain("新增联系方式");
  });
  it("失败与崩溃中的任务保持未完成状态", () => {
    for (const status of ["pending", "running", "failed"] as const) expect(workflowUnfinished({ status } as ListWorkflow)).toBe(true);
    for (const status of ["completed", "cancelled"] as const) expect(workflowUnfinished({ status } as ListWorkflow)).toBe(false);
    expect(workflowUnfinished(null)).toBe(false);
  });
  it("追加结果区分已有成员与可选新成员", () => {
    expect(workflowSummary("fsa", { fetched: 80, already_in_list: 50, pool: 30, selected: 20, created: 15, linked: 5 })).toBe("名录 80 家，已有 50 家，剩余可选 30 家，本次选入 20 家（新增 15，关联已有 5）");
  });
  it("联系方式部分失败仍展示失败与剩余项", () => {
    expect(workflowSummary("contacts", { totals: { succeeded: 18, failed: 2, pending: 4, running: 1 } })).toBe("成功 18，失败 2，待处理 5");
    expect(workflowSummary("contacts")).toBeUndefined();
  });
});


describe("全量名单读取", () => {
  it("读取超过 500 家的全部页", async () => {
    const mocked = vi.mocked(api);
    mocked.mockReset();
    mocked.mockResolvedValueOnce(Array.from({ length: 500 }, (_, id) => ({ id }))).mockResolvedValueOnce([{ id: 500 }, { id: 501 }]);
    const rows = await getAllBatchLeads<{ id: number }>("完整 名单");
    expect(rows).toHaveLength(502);
    expect(mocked).toHaveBeenNthCalledWith(2, "/api/leads?batch_key=%E5%AE%8C%E6%95%B4%20%E5%90%8D%E5%8D%95&limit=500&offset=500");
  });
  it("获取失败不返回不完整名单", async () => {
    const mocked = vi.mocked(api);
    mocked.mockReset();
    mocked.mockResolvedValueOnce(Array(500).fill({ id: 1 })).mockRejectedValueOnce(new Error("network"));
    await expect(getAllBatchLeads("full")).rejects.toThrow("network");
  });
});


it("失败可以重试但不会阻止名单操作", () => {
  expect(workflowBlocksActions({ status: "failed" } as ListWorkflow)).toBe(false);
  expect(workflowUnfinished({ status: "failed" } as ListWorkflow)).toBe(true);
  expect(workflowBlocksActions({ status: "running" } as ListWorkflow)).toBe(true);
});


describe("官网读取统计", () => {
  it("已找到的联系方式不因缺少核验资料显示成待处理", () => {
    const summary = workflowSummary("contacts", {totals: {
      read_complete: 4, with_contacts: 4, auto_admitted: 1, admission_pending: 3, pending: 0,
    }});
    expect(summary).toContain("找到联系方式 4 家");
    expect(summary).toContain("待处理 0");
    expect(summary).not.toMatch(/准入|待补/);
  });
  it("部分读取和完全失败分开，不把无官网或旧记录当作成功", () => {
    expect(workflowSummary("contacts", { totals: { read_complete: 36, read_partial: 18, read_failed: 61, with_contacts: 77, no_website: 2, read_unknown: 3, pending: 1, running: 1 } })).toBe("读取完成 36，部分读取 18，读取失败 61，无官网 2，读取情况待确认 3；找到联系方式 77 家；待处理 2");
  });
});


it("区分网络、网站响应和页面内容问题", () => {
  expect(contactFailureLabel("ConnectError: SSL UNEXPECTED_EOF")).toContain("SSL");
  expect(contactFailureLabel("ReadTimeout: timed out")).toContain("超时");
  expect(contactFailureLabel("HTTP 502（unknown）")).toContain("5xx");
  expect(contactFailureLabel("HTTP 200（pdf）")).toContain("不是可读取的网页");
});


it("网站同步结果不再表示身份核验", () => {
  expect(workflowSummary("google_sync", { synced: 2 })).toContain("来源网站可直接使用");
  expect(workflowSummary("google", { synced: 1 })).toBe("网站来源同步 1 家");
});
