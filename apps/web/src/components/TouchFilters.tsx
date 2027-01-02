"use client";

import { FilterOutlined } from "@ant-design/icons";
import { Button, Popover, Select, Tag } from "antd";
import { useState } from "react";
import { CHANNELS } from "@/lib/communication";
import { TOUCH_FIELDS, type TouchFilters } from "@/lib/sales-workspace";

const states = [
  { value: "untouched", label: "未触达" },
  { value: "contacted", label: "已触达" },
  { value: "multiple", label: "多渠道触达" },
  { value: "unanswered", label: "最近发出后未回复" },
  { value: "overdue", label: "超过 3 天未回复" },
  { value: "replied", label: "曾有回复" },
];
const channels = [...CHANNELS, { value: "post", label: "邮寄" }];
const titles = { touch_state: "触达情况", touch_channel: "已用渠道", untouched_channel: "未用渠道" };

type Props = { value: TouchFilters; onChange: (filters: TouchFilters) => void };

export function TouchFilterButton({ value, onChange }: Props) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<TouchFilters>({});
  const count = Object.keys(value).length;
  const content = <div className="sales-touch-panel" onKeyDown={e => {
    if (e.key === "Escape") setOpen(false);
  }}>
    {TOUCH_FIELDS.map(key => {
      const state = key === "touch_state";
      const opposite = key === "touch_channel" ? draft.untouched_channel : draft.touch_channel;
      return <div key={key}>
        <div>{titles[key]}</div>
        <Select aria-label={titles[key]} allowClear placeholder="不限" value={draft[key]}
          disabled={key === "touch_channel" && draft.touch_state === "untouched"}
          options={state ? states : channels.map(c => ({...c, disabled: c.value === opposite}))}
          onChange={selected => {
            const next = { ...draft };
            if (selected) next[key] = selected;
            else delete next[key];
            if (next.touch_state === "untouched") delete next.touch_channel;
            setDraft(next);
          }} />
      </div>;
    })}
    <div className="sales-muted">已用渠道含已发送和已提交发送，不代表送达。未回复时长从门店最近一次外发算起。</div>
    <div className="sales-heading">
      <Button type="text" onClick={() => { onChange({}); setOpen(false); }}>清除触达条件</Button>
      <Button type="primary" onClick={() => { onChange(draft); setOpen(false); }}>应用筛选</Button>
    </div>
  </div>;
  return <Popover trigger="click" placement="bottom" open={open} onOpenChange={next => {
    if (next) setDraft(value);
    setOpen(next);
  }} content={content}>
    <Button className="sales-touch-trigger" aria-expanded={open} icon={<FilterOutlined aria-hidden />}
      type={count ? "primary" : "default"}>触达筛选{count ? " · " + count : ""}</Button>
  </Popover>;
}

export function TouchFilterTags({ value, onChange }: Props) {
  if (!Object.keys(value).length) return null;
  return <div className="sales-touch-tags" role="group" aria-label="当前触达条件">
    {TOUCH_FIELDS.map(key => {
      if (!value[key]) return null;
      const options = key === "touch_state" ? states : channels;
      const label = options.find(o => o.value === value[key])?.label || value[key];
      return <Tag key={key} closable onClose={event => {
        event.preventDefault();
        const next = { ...value };
        delete next[key];
        onChange(next);
      }}>{key === "touch_state" ? label : titles[key] + " · " + label}</Tag>;
    })}
  </div>;
}
