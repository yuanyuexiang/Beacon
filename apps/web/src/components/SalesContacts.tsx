"use client";
import { Alert, Button, Drawer, Empty, Space, Tag, Typography } from "antd";
import { LeftOutlined, RightOutlined } from "@ant-design/icons";
import Link from "next/link";
import { useState } from "react";
import { channelLabel } from "@/lib/format";
import { previewContacts, scanText, shortAddress, type ContactPreview, type SalesRow } from "@/lib/sales-workspace";
import { displayTime } from "./LeadTimes";
import PrepareOutreach from "./PrepareOutreach";
import AccessButton from "./AccessButton";

function ScanStatus({ row, expanded }: { row: SalesRow; expanded?: boolean }) {
  const status = row.list_summary?.contact_state;
  const warning = status === "partial" || status === "failed";
  const text = scanText(row);
  const pending = row.list_summary?.unconfirmed_sources;
  return <>
    {text && (expanded || !row.contact_count || warning || row.list_summary?.scan_kind === "source" || row.list_summary?.needs_lookup) &&
      <div className={warning ? "sales-warning" : "sales-muted"}>{text}</div>}
    {!!pending && !row.list_summary?.unconfirmed_phones?.length && <div className="sales-warning">{pending} 项来源待核对</div>}
  </>;
}

/** 来源号码没有联系人 ID，只供核对，不能交给准备消息流程。 */
export function SourcePhones({ phones, onReview }: { phones?: string[]; onReview?: (value: string) => void }) {
  if (!phones?.length) return null;
  return <Alert type="warning" message="来源号码待核对" style={{ marginBlock: 12 }}
    description={<div className="sales-values">
      <div>Google Places 匹配到多个地点，请核对号码归属后再记录。</div>
      {phones.map(phone => <div className="sales-heading" key={phone}>
        <strong>{phone}</strong>
        {onReview && <AccessButton size="small" onClick={() => onReview(phone)}>核对并添加</AccessButton>}
      </div>)}
    </div>} />;
}

export function ContactCell({ row, channel, query, open, detail }: {
  row: SalesRow; channel?: string; query: string; open: () => void; detail: string;
}) {
  const values = previewContacts(row.list_summary?.contacts || [], channel, query);
  const phones = row.list_summary?.unconfirmed_phones;
  return <div className="sales-values">
    {values.map(c => <div key={c.id} className="sales-value">
      <span>{channelLabel(c.channel, c.contact_ref)}</span>
      <Typography.Text copyable={{ text: c.contact_ref }} type={c.selectable ? undefined : "secondary"}
        title={c.contact_ref}>{shortAddress(c)}{!c.selectable && "（停用）"}</Typography.Text>
    </div>)}
    {!!phones?.length && <div className="sales-warning">
      待核对电话　{phones[0]}{phones.length > 1 && ` 等 ${phones.length} 个`}
    </div>}
    <div className="sales-inline">
      {values.length ? <Button type="link" size="small" onClick={open}>
        {row.contact_count > values.length ? "全部 " + row.contact_count + " 项" : "查看联系方式"}
      </Button> : row.contact_count > 0 ? <Link href={detail}>查看 {row.contact_count} 项联系方式</Link>
        : phones?.length ? <Button type="link" size="small" onClick={open}>查看候选号码</Button> : null}
      <ScanStatus row={row} />
    </div>
  </div>;
}

type ContactDrawerProps = {
  rows: SalesRow[];
  row: SalesRow;
  onChange: (id?: string) => void;
  returnTo: string;
  canWrite: boolean;
  refresh: () => void;
};

export function ContactDrawer({ rows, row, onChange, returnTo, canWrite, refresh }: ContactDrawerProps) {
  const [target, setTarget] = useState<ContactPreview>();
  const [busy, setBusy] = useState(false);
  const index = rows.findIndex(r => r.id === row.id);
  const data = row.list_summary?.contacts || [];
  const phones = row.list_summary?.unconfirmed_phones;
  const checkedAt = row.list_summary?.activity_times?.contacts;
  const details = "/leads/" + row.id + "?section=contacts&returnTo=" + encodeURIComponent(returnTo);
  return <Drawer title={row.name} open width={target ? 780 : 540} onClose={() => { if (!busy) onChange(); }}
    closable={!busy} keyboard={!busy} maskClosable={!busy}
    extra={target ? <Button disabled={busy} onClick={() => { setTarget(undefined); refresh(); }}>返回联系方式</Button> :
      <Space.Compact>
        <Button aria-label="上一家" icon={<LeftOutlined />} disabled={index <= 0} onClick={() => onChange(rows[index-1].id)} />
        <Button aria-label="下一家" icon={<RightOutlined />} disabled={index < 0 || index >= rows.length-1} onClick={() => onChange(rows[index+1].id)} />
      </Space.Compact>}>
    {target ? <PrepareOutreach open embedded initialChannel={target.channel} initialContactId={target.id}
      leadIds={[row.id]} returnTo={returnTo} onSelectionBusyChange={setBusy} onClose={() => setTarget(undefined)} /> :
      <>
        <div className="sales-inline"><strong>联系方式 · {data.length} 项</strong><ScanStatus row={row} expanded /></div>
        {checkedAt && <div className="sales-muted">{row.list_summary?.scan_kind === "source" ? "最近同步" : "最近查找"}　{displayTime(checkedAt)}</div>}
        {!data.length && !phones?.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无已记录的联系方式" />}
        {data.map(c => <section key={c.id} className="sales-detail">
          <div className="sales-heading">
            <Space wrap><strong>{channelLabel(c.channel, c.contact_ref)}</strong>
              {c.recommended && c.selectable && <Tag color="green">推荐</Tag>}</Space>
            {canWrite && c.selectable && <Button size="small" onClick={() => setTarget(c)}>准备消息</Button>}
          </div>
          <Typography.Text copyable>{c.contact_ref}</Typography.Text>
          <div className="sales-muted">来源　{c.contact_source || "未记录来源"}<br />记录时间　{displayTime(c.contact_collected_at)}</div>
          {c.note && <div>备注　{c.note}</div>}
          {!c.selectable && <Alert type="warning" message={c.reason || "该联系方式已停用"} />}
        </section>)}
        <SourcePhones phones={phones} />
        <Link href={details}>{phones?.length ? "前往门店详情核对号码" : "查看门店详情与核验记录"} →</Link>
      </>}
  </Drawer>;
}
