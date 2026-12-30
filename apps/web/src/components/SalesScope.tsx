"use client";
import { Alert, Radio, Space } from "antd";
import type { SalesScope, Scope } from "@/lib/sales-workspace";

export default function SalesScopePicker({ scope, value, onChange, disabled, batch }: {
  scope: SalesScope; value?: Scope; onChange: (value: Scope) => void; disabled: boolean; batch: boolean;
}) {
  const choices = [
    { value: "selected", label: "已勾选", ids: scope.selected },
    { value: "filtered", label: "当前筛选结果", ids: scope.filtered },
    ...(batch && scope.all.length > scope.filtered.length ? [{ value: "all", label: "整份名单", ids: scope.all }] : [])
  ];
  return <div style={{marginBottom:18}}>
    <p>处理范围（包含其他分页）</p>
    <Radio.Group aria-label="处理范围" disabled={disabled} value={value} onChange={e => onChange(e.target.value)}>
      <Space direction="vertical">{choices.filter(c => c.ids.length).map(c =>
        <Radio key={c.value} value={c.value} disabled={c.ids.length > 5000}>{c.label} {c.ids.length} 家
          {c.ids.length > 5000 ? "（超过 5000 家，请缩小范围）" : ""}</Radio>)}</Space>
    </Radio.Group>
    {value === "selected" && scope.outside > 0 && <Alert type="warning" message={"有 " + scope.outside + " 家勾选门店在筛选范围外，也会处理。"} />}
    {value === "all" && <Alert type="warning" message="将包含当前筛选结果之外的门店。" />}
  </div>;
}
