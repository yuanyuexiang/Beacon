"use client";

import { Alert, Checkbox, DatePicker, Form, Input, Modal, Radio, Select, Space, Typography } from "antd";
import dayjs from "dayjs";
import { useEffect, useState } from "react";
import Button from "@/components/AccessButton";
import { api, json } from "@/lib/api";
import {
  type Conditions, type EvidenceInput, type Requirement, type ReviewInput,
  evidenceDateIssue, restoreReview, reviewPayload, screening, screeningDeadline,
} from "@/lib/channel-conditions";
import type { LeadContext } from "@/lib/communication";

type Props = {
  leadId: string;
  contactId: string;
  contact?: string | null;
  busy?: boolean;
  onChanged: () => Promise<void>;
};

const dateFormat = "YYYY-MM-DD HH:mm:ss";
const gap = { marginBottom: 12 };

function EvidenceFields({ requirement, required }: { requirement: Requirement; required: boolean }) {
  const { key, label, hint } = requirement;
  const form = Form.useFormInstance<ReviewInput>();
  const entry: EvidenceInput | undefined = Form.useWatch(["evidence", key], form);
  const deadline = screeningDeadline(entry);
  const warning = evidenceDateIssue(entry);
  const name = (field: keyof EvidenceInput) => ["evidence", key, field];
  const isScreening = screening(key);
  return <section aria-label={label} style={{ padding: 14, border: "1px solid #e6e6e6", borderRadius: 8, ...gap }}>
    <Typography.Text strong>{label}</Typography.Text>
    <Typography.Paragraph type="secondary">{hint}</Typography.Paragraph>
    {isScreening && <Form.Item name={name("result")} label="筛查结果"
      rules={required ? [{ required: true, message: "请选择实际核对结果" }] : []}>
      <Select allowClear placeholder="请根据实际记录选择" options={[
        { value: "clear", label: "查询未登记（系统有效期最长 28 天）" },
        { value: "specific_consent", label: "已有针对本方的有效来电同意" },
      ]} />
    </Form.Item>}
    <Form.Item name={name("source")} label="证据来源／记录编号"
      rules={required ? [{ required: true, min: 3, transform: v => v?.trim(), message: "请填写至少 3 个字符的来源或编号" }] : []}>
      <Input maxLength={500} placeholder={isScreening ? "填写筛查报告或客户同意记录的来源与编号" : "来源页面或客户授权记录编号"} />
    </Form.Item>
    <Form.Item name={name("detail")} label="原文及核对结果"
      rules={required ? [{ required: true, min: 10, transform: v => v?.trim(), message: "请填写至少 10 个字符的核对记录" }] : []}>
      <Input.TextArea rows={2} maxLength={2500} placeholder={isScreening
        ? entry?.result === "specific_consent" ? "记录谁在何时允许本方拨打哪个号码，以及所同意的用途" : "记录实际查询的号码、日期和结果"
        : "引用原文，说明本次联系适用的范围"} />
    </Form.Item>
    <Space wrap align="start">
      <Form.Item name={name("checked_at")} label="实际核对时间" style={{ marginBottom: 4 }}
        rules={required ? [{ required: true, message: "请选择实际核对时间" }] : []}>
        <DatePicker showTime />
      </Form.Item>
      <Form.Item name={name("expires_at")} label="下次复核／依据到期" style={{ marginBottom: 4 }}
        help={warning} validateStatus={warning ? required ? "error" : "warning" : undefined}
        dependencies={[name("checked_at"), name("result")]}
        rules={required ? [
          { required: true, message: "请选择复核或到期时间" },
          { validator: async () => {
            const issue = evidenceDateIssue(form.getFieldValue(["evidence", key]));
            if (issue) throw new Error(issue);
          } },
        ] : []}>
        <DatePicker showTime />
      </Form.Item>
    </Space>
    {deadline && <div><Typography.Text type="secondary">本次筛查最晚有效至 {deadline.format(dateFormat)}</Typography.Text></div>}
  </section>;
}

export default function ChannelConditions(props: Props) {
  const [open, setOpen] = useState(false);
  return <>
    <Button size="small" type="link" disabled={props.busy} onClick={() => setOpen(true)}>联系记录与禁联设置</Button>
    {open && <ReviewModal key={props.leadId + ":" + props.contactId} {...props} close={() => setOpen(false)} />}
  </>;
}

function ReviewModal({ leadId, contactId, contact, onChanged, close }: Props & { close: () => void }) {
  const [form] = Form.useForm<ReviewInput>();
  const [modal, modalContext] = Modal.useModal();
  const [loading, setLoading] = useState(true), [saving, setSaving] = useState(false);
  const [researching, setResearching] = useState(false), [dirty, setDirty] = useState(false);
  const [data, setData] = useState<Conditions>(), [error, setError] = useState<string>();
  const [confirmed, setConfirmed] = useState(false);
  const [openedAt] = useState(Date.now);
  const [context, setContext] = useState<LeadContext>();
  const decision = Form.useWatch("decision", form);
  const purpose = Form.useWatch("purpose", form) || "business_marketing";
  const contentId = Form.useWatch("content_id", form);
  const reply = purpose === "requested_reply";
  const allowed = decision === "allowed";
  const phone = data?.requirements.some(r => screening(r.key));
  const requirements = (reply ? data?.reply_requirements : data?.requirements) || [];
  const current = context?.contacts?.find(c => c.id === contactId);
  const due = current?.review_due_at && dayjs(current.review_due_at);
  const expired = due && due.valueOf() <= openedAt;
  const messages = (context?.contents || []).filter(message =>
    (!message.channel || message.channel === current?.channel) && (!message.recipient_id || message.recipient_id === contactId)
  );
  const selected = messages.find(m => m.id === contentId);
  const locked = loading || saving || researching;
  const endpoint = `/api/leads/${leadId}/contacts/${contactId}/conditions`;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    Promise.all([
      api<Conditions>(endpoint, { signal }),
      api<LeadContext>(`/api/communication/leads/${leadId}`, { signal }),
    ]).then(([conditions, lead]) => {
      if (signal.aborted) return;
      setData(conditions);
      setContext(lead);
      form.setFieldsValue(restoreReview(conditions.record, lead.contacts.find(c => c.id === contactId)?.eligibility));
    }).catch(e => { if (!signal.aborted) setError(e.message); })
      .finally(() => { if (!signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [endpoint, leadId, contactId, form]);

  useEffect(() => {
    if (!dirty) return;
    const guard = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirty]);

  const cancel = () => {
    if (saving || researching) return;
    if (!dirty) return close();
    modal.confirm({
      title: "放弃未保存的核对内容？",
      content: "关闭后，本次填写的联系依据和审核说明都会丢失。",
      okText: "放弃修改", cancelText: "继续填写", okButtonProps: { danger: true }, onOk: close,
    });
  };

  const research = async () => {
    if (dirty || locked) return;
    setResearching(true);
    setError(undefined);
    try {
      await api(`/api/leads/${leadId}/auto-admission`, { method: "POST" });
      setData(await api<Conditions>(endpoint));
      await onChanged();
    } catch (e) { setError((e as Error).message); }
    finally { setResearching(false); }
  };

  const save = async (values: ReviewInput) => {
    if (locked || !data || (values.decision === "allowed" && !confirmed)) return;
    setSaving(true);
    setError(undefined);
    try {
      await api(endpoint, json(reviewPayload(values, requirements, confirmed)));
      setDirty(false);
      setConfirmed(false);
      await onChanged();
      close();
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  };

  return <Modal title="联系记录与禁联设置" open onCancel={cancel} onOk={() => form.submit()}
    okText="保存核对结果" confirmLoading={saving} okButtonProps={{ disabled: locked || !data || (allowed && !confirmed) }}
    width={680} style={{ top: 24 }} styles={{ body: { maxHeight: "calc(100vh - 180px)", overflowY: "auto", paddingRight: 8 } }}>
    {modalContext}
    {loading && <Typography.Paragraph>正在读取联系依据…</Typography.Paragraph>}
    {error && <Alert showIcon type="error" message={error} style={gap} />}
    <Form form={form} layout="vertical" style={{ display: data ? "block" : "none" }} disabled={locked}
      scrollToFirstError onFinish={save} onValuesChange={changed => {
        setDirty(true);
        setConfirmed(false);
        setError(undefined);
        if ("purpose" in changed && decision !== "blocked") form.setFieldValue("decision", "unknown");
      }}>
      {phone ? <>
        <Typography.Paragraph strong>电话联系记录 · {contact}</Typography.Paragraph>
        <Alert type={expired ? "warning" : "info"} showIcon style={gap}
          message={due ? `${expired ? "上次记录已到期" : "下次复核时间"} · ${due.format(dateFormat)}` : "可选填电话核对记录"}
          description="核对记录仅供参考，缺失或到期不影响拨打准备。标为「不应联系」后会停止触达。" />
      </> : <>
        <Typography.Paragraph strong>{contact}</Typography.Paragraph>
        <Alert type="info" showIcon message="核对记录可选，缺失或到期不影响逐条触达。标为「不应联系」后会停止触达。" description={data?.execution} style={gap} />
        {data?.legacy && <Typography.Paragraph type="secondary">旧审核记录已保留。仅在确有依据时选择「依据已核对」。</Typography.Paragraph>}
        <Button loading={researching} disabled={dirty || locked} onClick={research} style={gap}>AI 补查归属与依据</Button>
        <Typography.Paragraph type="secondary">{dirty ? "有未保存的修改，请先保存再补查。" : "AI 查找官网事实，不会推断客户同意、TPS 筛查结果或平台权限。"}</Typography.Paragraph>
      </>}
      <Form.Item name="purpose" label={phone ? "拨打目的" : "本次动作"} style={gap}>
        {phone ? <Radio.Group options={[
          { value: "business_marketing", label: "主动营销电话" },
          { value: "requested_reply", label: "客户明确要求回电" },
        ]} /> : <Select options={[
          { value: "business_marketing", label: "主动业务联系／营销跟进" },
          { value: "requested_reply", label: "回复客户明确提出的请求" },
        ]} />}
      </Form.Item>
      {phone && <Typography.Paragraph type="secondary">{reply
        ? "如要记录客户的回电请求，请引用原话、时间和来源，并选择对应话术。"
        : "如要标记为「依据已核对」，请分别记录 TPS 和 CTPS 的实际核对结果。未登记结果的有效期最长为 28 天。"
      }</Typography.Paragraph>}
      {reply && <Form.Item name="content_id" label="仅适用于这份回复" rules={allowed ? [
        { required: true, message: "请选择本次回复的内容" },
        { validator: async (_, value) => {
          if (value && !messages.some(m => m.id === value)) throw new Error("请重新选择可核对的回复内容");
        } },
      ] : []} extra={selected?.body_text || (!messages.length ? "暂无回复内容，请先起草并保存。" : undefined)}>
        <Select placeholder="请选择本次回复" options={messages.map(m => ({ value: m.id, label: `v${m.version} · ${m.subject || m.body_text?.slice(0, 64) || "回复消息"}` }))} />
      </Form.Item>}
      <Form.Item name="decision" label="核对结果" rules={[{ required: true }]}>
        <Select options={[
          { value: "unknown", label: "未核对" },
          { value: "allowed", label: "依据已核对" },
          { value: "blocked", label: "不应联系" },
        ]} />
      </Form.Item>
      {current?.eligibility === "blocked" && decision && decision !== "blocked" &&
        <Alert type="warning" showIcon style={gap} message="保存后将解除这条联系方式的禁联标记。客户拒收记录仍会生效。" />}
      {requirements.map(r => <EvidenceFields key={r.key} requirement={r} required={allowed} />)}
      <Form.Item name={["notes", purpose]} label="本次联系目的与审核说明"
        rules={[{ required: true, min: 5, transform: v => v?.trim(), message: "请填写至少 5 个字符的审核说明" }]}>
        <Input.TextArea rows={2} maxLength={1500} placeholder="说明本次联系目的、审核结果及适用范围" />
      </Form.Item>
      {allowed && <Checkbox checked={confirmed} onChange={e => { setConfirmed(e.target.checked); setDirty(true); }}>
        我已核对上述真实依据及适用范围
      </Checkbox>}
      {dirty && <div><Typography.Text type="secondary">有未保存的修改。保存时只提交当前用途的依据和说明。</Typography.Text></div>}
    </Form>
  </Modal>;
}
