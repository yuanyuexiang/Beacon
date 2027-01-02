import { describe, expect, it } from "vitest";
import { initiallyPicked } from "../src/lib/contact-ranking";
import { leadNextAction, type ListSummary } from "../src/lib/lead-list";
import { fixedRange, makeScope, parseSubset, previewContacts, readTouchFilters, scanText, shortAddress, viewParams } from "../src/lib/sales-workspace";

const contact = (channel: string, value: string, selectable = true) => ({
  id: value, contact_ref: value, channel, selectable,
});
const values = [
  contact("email","closed@example.invalid",false), contact("phone","+44 1632 960000"),
  contact("email","team@example.invalid"), contact("email","orders@example.invalid"),
  contact("facebook","https://www.facebook.com/profile.php?id=12345"),
];

describe("跨名单联系方式", () => {
  const source = (summary: Partial<ListSummary> = {}) => ({
    name: "Cafe", id: "source", contact_count: 0, website: "https://cafe.example",
    list_summary: { menu_status: "missing", channels: [], scan_kind: "source" as const,
      needs_lookup: true, contact_state: "unsearched", ...summary },
  });
  it("来源已记录电话，官网仍可补查，不显示尚未查找", () => {
    const row = { ...source({ contact_state: "found", contacts: [values[1]] }), contact_count: 1 };
    expect(scanText(row)).toBe("来源已同步 · 官网待查");
    expect(scanText({ ...row, website: null })).toBe("来源已同步");
    expect(scanText({ ...row, list_summary: { ...row.list_summary, scan_kind: null, contact_state: "unsearched" } })).toBe("");
    expect(leadNextAction(row).target).toBe("prepare");
  });
  it("区分未同步、来源无直接联系方式和暂无官网", () => {
    expect(scanText(source({ scan_kind: null }))).toBe("尚未查找");
    expect(scanText(source())).toBe("来源未提供联系方式，可查官网");
    expect(scanText({ ...source({ contact_state: "no_source" }), website: null })).toBe("来源未提供联系方式");
    expect(scanText(source({ contact_state: "skipped" }))).toBe("已跳过");
  });
  it("待核对号码不冒充已记录的联系人，兼容旧版只返回数量", () => {
    const row = source({ unconfirmed_phones: ["+441632960000"] });
    expect(scanText(row)).toBe("官网待查");
    expect(leadNextAction(row)).toEqual({ text: "核对来源号码", target: "contacts" });
    expect(scanText(source({ scan_kind: undefined, unconfirmed_sources: 1 }))).toBe("");
    expect(scanText(source({ scan_kind: "contacts", contact_state: "failed", unconfirmed_sources: 1 }))).toBe("读取失败");
  });
  it("首屏显示不同渠道，搜索命中和渠道切换优先，不改变原记录", () => {
    expect(previewContacts(values)).toEqual([values[2],values[1],values[4]]);
    expect(previewContacts(values,"facebook")[0]).toBe(values[4]);
    expect(shortAddress(values[4])).toBe("12345");
    expect(previewContacts(values,"","ORDERS")[0]).toBe(values[3]);
    expect(previewContacts(values,"","1632 960000")[0]).toBe(values[1]);
    expect(previewContacts(values,"","closed")[0].selectable).toBe(false);
    expect(values).toHaveLength(5);
  });
  it("未核对的冲突号码不预先勾选",()=>{
    expect(initiallyPicked({recorded:false,suppressed:false,requires_source_review:true,assessment:{recommendation:"recommended"}})).toBe(false);
  });
  it("单独标出邮箱补查结果，部分失败不覆盖已记录数量",()=>{
    expect(scanText({name:"Test",id:"1",contact_count:1,list_summary:{
      channels:["phone"],menu_status:"missing",contact_state:"partial",scan_kind:"email_backfill",
    }})).toBe("邮箱补查 · 部分页面失败");
  });
  it("只恢复当前名单的范围，错误或空范围不扩大",()=>{
    const value=JSON.stringify({batch:"test",ids:["1","2","2"]});
    expect(parseSubset(value,"test")).toEqual(["1","2"]);
    expect(parseSubset(value,"other")).toBeNull();
    expect(parseSubset("broken","test")).toBeNull();
    expect(parseSubset('{"batch":"test","ids":[]}',"test")).toBeNull();
  });
  it("过期与超限范围拒绝执行，筛选外勾选另行提示",()=>{
    const scope=makeScope(["1","2"],["1"],["1","2","3"]);
    expect(scope.outside).toBe(1);
    expect(fixedRange(scope,undefined,scope)).toEqual([]);
    expect(fixedRange(scope,"selected",scope)).toEqual(["1","2"]);
    expect(fixedRange(scope,"filtered",{...scope,filtered:["2"]})).toEqual([]);
    expect(fixedRange(scope,"all",{...scope,all:["1","2"]})).toEqual([]);
    const large={...scope,filtered:Array.from({length:5001},(_,i)=>String(i))};
    expect(fixedRange(large,"filtered",large)).toEqual([]);
  });
  it("保存条件不保存邮箱搜索、页码和临时选择范围",()=>{
    expect(viewParams(new URLSearchParams({q:"info@example.invalid",batch:"test",subset:"temp",page:"2",channel:"email",follow:"uncontacted"})))
      .toBe("batch=test&channel=email&follow=uncontacted");
  });
});

it("常用视图独立保存联系方式渠道和历史触达组合", () => {
  const filters = { touch_channel: "email", untouched_channel: "whatsapp", touch_state: "overdue" };
  const params = new URLSearchParams({ ...filters, channel: "whatsapp", q: "hello@example.org", page: "2" });
  const view = new URLSearchParams(viewParams(params));
  expect(readTouchFilters(view)).toEqual(filters);
  expect(Object.fromEntries(view)).toEqual({ ...filters, channel: "whatsapp" });
  expect(readTouchFilters(new URLSearchParams("touch_channel=&follow=follow_due"))).toEqual({});
});
