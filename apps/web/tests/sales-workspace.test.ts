import { describe, expect, it } from "vitest";
import { initiallyPicked } from "../src/lib/contact-ranking";
import { fixedRange, makeScope, parseSubset, previewContacts, scanText, shortAddress, viewParams } from "../src/lib/sales-workspace";

const contact = (channel: string, value: string, selectable = true) => ({
  id: value, contact_ref: value, channel, selectable,
});
const values = [
  contact("email","closed@example.invalid",false), contact("phone","+44 1632 960000"),
  contact("email","team@example.invalid"), contact("email","orders@example.invalid"),
  contact("facebook","https://www.facebook.com/profile.php?id=12345"),
];

describe("跨名单联系方式", () => {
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
