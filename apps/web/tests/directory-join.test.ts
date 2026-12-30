import { describe, expect, it } from "vitest";
import {
  batchNameError, joinScope, salesListUrl, suggestedBatchName, type DirectoryFilter,
} from "../src/lib/directory-join";

const filter: DirectoryFilter = { authority_id: 277, q: "100% Cafe", view: "changed", business_type_id: 7844 };

describe("从门店池加入销售名单", () => {
  it("承接全部筛选条件，不按当前分页截断", () => {
    expect(joinScope(filter, [])).toEqual({ ...filter, scope: "filtered" });
  });

  it("冻结勾选范围，切换页面或改变原数组都不扩大预览", () => {
    const ids = [1, 215, 1];
    const snapshot = joinScope(filter, ids);
    ids.push(300);
    expect(snapshot).toEqual({ ...filter, scope: "selected", fhrsids: [1, 215] });
  });

  it("按地区、门店类型和日期建议唯一且可编辑的名单名", () => {
    const when = new Date(2026, 11, 30);
    const name = suggestedBatchName("Aberdeen City", 7844, when, []);
    expect(name).toBe("Aberdeen City · 外卖店 · 12 月 30 日");
    expect(suggestedBatchName("Aberdeen City", 7844, when, [{ batch_key: name, candidate_count: 90 }])).toBe(name + " (2)");
    expect(batchNameError(suggestedBatchName("A/B".repeat(30), 7844, when, []))).toBeUndefined();
  });

  it("不把无效名称当作名单路径，批次和门店范围分别编码", () => {
    for (const bad of ["", " ", ".", "..", "A/B", "a\\b", "#123", "A?B", "abc".repeat(25)]) {
      expect(batchNameError(bad)).toBeTruthy();
    }
    const url = new URL(salesListUrl("A & B + C", "sample"), "https://example.invalid");
    expect(url.pathname).toBe("/leads");
    expect(url.searchParams.get("batch")).toBe("A & B + C");
    expect(url.searchParams.get("subset")).toBe("sample");
  });
});
