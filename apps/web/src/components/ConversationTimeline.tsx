"use client";
import { Button, Collapse, Empty, Select, Space, Tag, Typography } from "antd";
import { ContactConversation, ConversationMessage, MESSAGE_STATES } from "@/lib/conversations";
import { activeMobileMailExecution, confirmedMailApp, MOBILE_LABELS, gmailDraftOpened, mobileMailStatus, thunderbirdConfirmation, usesMailAppAccount } from "@/lib/mobile-channels";
import { Contact } from "@/lib/communication";
import { channelLabel } from "@/lib/format";
import { ReactNode, useEffect, useRef } from "react";

const sources: Record<string,string> = { gmail:"Gmail", manual:"人工记录", mobile:"手机执行", meta:"Meta API（已停用）", social:"Meta API（已停用）" };
export default function ConversationTimeline({ conversation, contacts, actions, onLink, onDelete, readOnly = false }: {
  conversation: ContactConversation; contacts: Contact[]; readOnly?: boolean;
  actions: (m:ConversationMessage) => ReactNode; onDelete?: (message: ConversationMessage) => void; onLink: (eventId:string, contactId:string) => void;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const previous = useRef("");
  const last = conversation.messages.at(-1)?.id;
  useEffect(() => {
    if (viewport.current && (previous.current !== conversation.id || atBottom.current)) {
      viewport.current.scrollTop = viewport.current.scrollHeight;
    }
    previous.current = conversation.id;
  }, [conversation.id,last]);
  return <div className="conversation-history" ref={viewport} aria-label="会话消息记录" onScroll={() => {
    const el=viewport.current; if(el) atBottom.current=el.scrollHeight-el.scrollTop-el.clientHeight < 80;
  }}>
    {!conversation.messages.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚无沟通记录，可在下方写第一条消息" />}
    {conversation.messages.map(m => {
      const currentAccount = usesMailAppAccount(m.mobile_engine);
      const confirmation = thunderbirdConfirmation(m.mobile_engine, m.status, m.mobile_reason_code, m.mobile_manually_resolved);
      const app = currentAccount || m.mobile_sender ? MOBILE_LABELS[confirmedMailApp(m.mobile_engine)] : undefined;
      return <article className={`conversation-message ${m.direction}`} key={m.id}>
      <div className="conversation-message-meta">{m.direction === "outbound" ? (["sent", "sent_manual", "sent_email", "sent_social"].includes(m.status) ? "我们发出" : "本次触达") : m.direction === "note" ? "备注" : "客户回复"} · {new Date(m.at).toLocaleString("zh-CN")}</div>
      <div className="conversation-bubble">
        {!currentAccount && m.mobile_sender && <Typography.Paragraph type="secondary" style={{overflowWrap:"anywhere",marginBottom:4}}>手机 Gmail · {m.mobile_sender}</Typography.Paragraph>}
        {m.subject && <Typography.Paragraph strong style={{marginBottom:8}}>{m.subject}</Typography.Paragraph>}
        <div style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{m.body}</div>
        {m.headers_only && <Typography.Paragraph type="secondary" style={{marginTop:8,marginBottom:0}}>仅同步了邮件头，尚未读取回复正文。</Typography.Paragraph>}
        <Space wrap style={{marginTop:10}}><Tag color={m.direction === "inbound" || m.status === "submitted" ? "green" : ["failed","blocked","unknown","needs_user","needs_action"].includes(m.status) ? "orange" : undefined}>{mobileMailStatus(m.mobile_engine, m.status, m.mobile_reason_code) || MESSAGE_STATES[m.status] || m.status}</Tag><Typography.Text type="secondary">{app ? `手机 ${app}` : sources[m.source] || (m.source.startsWith("mobile") ? "手机回填" : m.source)}</Typography.Text>
          {confirmation && <Typography.Text type="secondary">{confirmation.source}</Typography.Text>}
        </Space>
        {!readOnly && m.can_delete && onDelete && <Button danger type="text" size="small" onClick={() => onDelete(m)}>删除记录</Button>}
        {gmailDraftOpened(m.mobile_engine, m.status, m.mobile_reason_code)
          ? <Typography.Paragraph type="secondary" style={{marginTop:8,marginBottom:0}}>这封邮件仅预填，请核对实际发送结果，切勿重发。</Typography.Paragraph>
          : m.error && (!confirmation || m.mobile_manually_resolved) && <Typography.Paragraph type={app && m.status === "sent" ? "secondary" : "warning"} style={{marginTop:8,marginBottom:0}}>{m.error}</Typography.Paragraph>}
        {m.task_id && (activeMobileMailExecution(m.mobile_engine, m.status)
          ? <div style={{marginTop:8}}>{actions(m)}</div>
          : <Collapse ghost size="small" items={[{key:"execution",label:app ? `${app} 执行详情` : "执行详情／截图",children:actions(m)}]} />)}
        {conversation.id === "unlinked" && m.event_id && <div style={{marginTop:12}}><Select disabled={readOnly} aria-label="关联回复联系方式" placeholder="选择对应联系方式" style={{width:"100%"}} options={contacts.filter(c => c.channel === m.channel).map(c => ({value:c.id,label:`${channelLabel(c.channel,c.contact_ref)} · ${c.contact_ref}`}))} onChange={value => onLink(m.event_id!,value)} /></div>}
      </div>
    </article>;
    })}
    {!!conversation.messages.length && <Button type="text" size="small" onClick={() => { const el=viewport.current; if(el) el.scrollTop=el.scrollHeight; }}>回到最新消息</Button>}
  </div>;
}
