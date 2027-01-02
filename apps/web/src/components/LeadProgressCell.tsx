"use client";

import {
  DownOutlined, FacebookOutlined, FormOutlined, GlobalOutlined, InstagramOutlined, LinkedinOutlined,
  MailOutlined, PhoneOutlined, RightOutlined, SendOutlined, TikTokOutlined, WhatsAppOutlined,
  XOutlined, YoutubeOutlined,
} from "@ant-design/icons";
import { Popover, Tag } from "antd";
import dayjs from "dayjs";
import Link from "next/link";
import { useId, useRef, useState } from "react";
import { PROGRESS, type Progress, type Touchpoint } from "@/lib/communication";
import { CHANNEL_LABEL, channelLabel } from "@/lib/format";
import { displayTime } from "./LeadTimes";
import styles from "./LeadProgressCell.module.css";

const icons: Record<string, typeof MailOutlined> = {
  email: MailOutlined, phone: PhoneOutlined, whatsapp: WhatsAppOutlined, facebook: FacebookOutlined,
  instagram: InstagramOutlined, linkedin: LinkedinOutlined, tiktok: TikTokOutlined, youtube: YoutubeOutlined,
  x: XOutlined, contact_form: FormOutlined, post: SendOutlined,
};
const tagColors: Record<string, string> = {
  replied: "green", suppressed: "red", send_failed: "red", send_unknown: "orange",
  phone_action: "orange", follow_due: "orange",
};
const results = {
  sent: "已发送", submitted: "已提交发送", replied: "已回复",
  failed: "发送失败", unknown: "待核对", needs_action: "待处理",
};

function shortTime(value: string) {
  const at = dayjs(value);
  if (!at.isValid()) return "未记录";
  const today = dayjs();
  if (at.isSame(today, "day")) return at.format("今天 HH:mm");
  if (at.isSame(today.subtract(1, "day"), "day")) return at.format("昨天 HH:mm");
  return at.format(at.isSame(today, "year") ? "MM/DD HH:mm" : "YYYY/MM/DD HH:mm");
}

function ChannelIcon({ channel }: { channel: string }) {
  const Icon = icons[channel] ?? GlobalOutlined;
  return <Icon aria-hidden className={styles.icon} data-channel={channel} />;
}

function ChannelResult({ point }: { point: Touchpoint }) {
  const { channel, result, contact_ref } = point;
  const label = channelLabel(channel, contact_ref);
  return <span className={styles.channel}>
    <ChannelIcon channel={channel} />
    <span className={styles.name}>{label}</span>
    <span data-result={result}>{channel === "phone" && result === "sent" ? "已联系" : results[result]}</span>
  </span>;
}

export function LeadProgressCell({ progress, historyHref }: { progress?: Progress; historyHref: string }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const panelId = useId();
  const status = progress?.status || "not_started";
  const points = progress?.touchpoints ?? [];
  const latest = points[0];
  const touched = progress?.touched_channels ?? [];
  const usedNames = touched.map(key => CHANNEL_LABEL[key] ?? key).join("、");
  const showUsed = touched.length > 1 || (touched.length === 1 && latest &&
    (latest.channel !== touched[0] || !["sent", "submitted", "replied"].includes(latest.result)));

  return <div className={styles.cell} onKeyDown={event => {
    if (open && event.key === "Escape") {
      event.stopPropagation();
      setOpen(false);
      trigger.current?.focus();
    }
  }}>
    <div className={styles.summary}>
      <Tag color={tagColors[status] || "blue"}>{PROGRESS[status] || "未准备"}</Tag>
      {showUsed && <span className={styles.used} role="img" aria-label={"已用渠道 " + usedNames} title={"已用渠道 · " + usedNames}>
        {touched.slice(0, 3).map(channel => <ChannelIcon key={channel} channel={channel} />)}
        {touched.length > 3 && "…"}
      </span>}
    </div>
    {latest ? <Popover
      trigger="click" placement="bottom" open={open} onOpenChange={setOpen} destroyOnHidden
      afterOpenChange={visible => { if (visible) panel.current?.focus({ preventScroll: true }); }}
      content={<div ref={panel} id={panelId} role="dialog" aria-label="各渠道最近记录" tabIndex={-1}
        className={styles.panel}>
        <strong>各渠道最近记录</strong>
        {touched.length > 0 && <div className="sales-muted">
          已使用渠道 · {usedNames}
        </div>}
        <ul className={styles.list} tabIndex={0} aria-label="按最近时间排序">
          {points.map(point => <li key={point.channel}>
            <ChannelResult point={point} />
            <div>{point.contact_ref || "联系方式未记录"}</div>
            <div className="sales-muted">{point.source && point.source + " · "}{point.operator || "操作人未记录"}</div>
            <time className="sales-muted" dateTime={point.at}>{displayTime(point.at)}</time>
            {point.result !== "unknown" && progress?.unknown_channels?.includes(point.channel) &&
              <div className="sales-warning">另有发送结果待核对</div>}
          </li>)}
        </ul>
        <Link className={styles.history} href={historyHref}>查看完整沟通记录 <RightOutlined aria-hidden /></Link>
      </div>}
    >
      <button ref={trigger} className={styles.trigger} type="button" aria-haspopup="dialog"
        aria-controls={open ? panelId : undefined} aria-expanded={open}>
        <span className={styles.srOnly}>查看渠道明细，共 {points.length} 个渠道，最近记录</span>
        <span className={styles.summary}>
          <ChannelResult point={latest} />
          {points.length > 1 && <span aria-hidden title="其他渠道记录" className={styles.more}>+{points.length - 1}</span>}
        </span>
        <span className={styles.time}>
          <time dateTime={latest.at} title={displayTime(latest.at)}>{shortTime(latest.at)}</time>
          <DownOutlined aria-hidden rotate={open ? 180 : 0} />
        </span>
      </button>
    </Popover> : progress?.last_contact_at && <div className="sales-muted">
      最近联系<br/>{displayTime(progress.last_contact_at)}
    </div>}
  </div>;
}
