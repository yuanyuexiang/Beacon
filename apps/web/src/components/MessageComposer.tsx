"use client";
import { Alert, Card, Checkbox, Collapse, DatePicker, Form, Input, Modal, Radio, Select, Space, Typography } from "antd";
import Link from "next/link";
import dayjs from "dayjs";
import { type ComponentRef, useEffect, useRef, useState } from "react";
import Button from "@/components/AccessButton";
import { canChooseMailPhone, executionPhoneId, confirmedMailApp, phoneMailApp, THUNDERBIRD_ENGINE, mailPreviewBlock, GMAIL_APP_ENGINE, GMAIL_PREFILL_ENGINE, gmailAutoSendUnsupported, GMAIL_UNSUPPORTED, GMAIL_UNSUPPORTED_DETAIL, supportsGmailPrefill, phoneStatusLabel, MOBILE_ACTIONS, MOBILE_LABELS, mobilePlatform, phoneUnavailableReason, ExecutionPhone } from "@/lib/mobile-channels";
import { MobileTask } from "./MobileChannel";
import ChannelConditions from "./ChannelConditions";
import { QUICK_REPLIES } from "@/lib/desk";
import { api, json } from "@/lib/api";
import { Assignee, Draft, MODES, taskLink } from "@/lib/communication";
import { channelLabel } from "@/lib/format";
import { contactRank, contactRestriction } from "@/lib/contact-ranking";
import { useOperator } from "@/lib/auth";
import { canComposeMessage, displayIssues, nextSendIssue } from "@/lib/sendflow";

type Phone = ExecutionPhone;
type Preview = { preview_hash: string; issues: string[]; payload: { from: string; to: string; subject: string; body: string; mode: string; mobile_context?: { device_id: string; device_label: string; payload: { sender: string; engine?: string; channel?: string; protocol?: number; sender_mode?: string; binding_revision?: string; action: string } } } };
export default function MessageComposer({ draft, assignees, returnTo, sender, optOut, resolveIdentity, preferredAnalysisId, onViewMenus, onChange, onWorkingChange, onResultChange, lockedRecipient = false, conversation = false }: { onResultChange?: (result?: {status:string;task_id:string;message:string}) => void | Promise<void>; conversation?: boolean; lockedRecipient?: boolean; draft: Draft; assignees: Assignee[]; returnTo: string; sender: string; optOut: string; resolveIdentity?: () => Promise<{sender:string;optOut:string}>; preferredAnalysisId?: string; onViewMenus?: () => void; onChange: (d: Draft) => void; onWorkingChange?: (id:string,active:boolean) => void }) {
  const { me } = useOperator();
  const readOnly = !["admin", "director", "member"].includes(me?.role || "");
  const piece = draft.context.contents.find(c => c.id === draft.content_id);
  const contact = draft.context.contacts.find(c => c.id === draft.eligibility_id);
  const leadSuppressed = draft.context.progress?.status === "suppressed";
  const canWrite = canComposeMessage(contact, draft.channel, leadSuppressed) && !readOnly;
  const [body, setBody] = useState(piece?.body_text || ""), [subject, setSubject] = useState(piece?.subject || "");
  const [operation, setOperation] = useState<string>();
  const [busy, setBusy] = useState(false), [saving, setSaving] = useState(false), [error, setError] = useState<string>();
  const [preview, setPreview] = useState<Preview>(), [confirmed, setConfirmed] = useState(false);
  const [issues, setIssues] = useState<string[]>([]), [section, setSection] = useState<string[]>([]);
  const [manual, setManual] = useState<{url?:string;address?:string;text:string}>();
  const workingCallback = useRef(onWorkingChange);
  useEffect(() => {workingCallback.current = onWorkingChange;},[onWorkingChange]);
  const [result, setResult] = useState<{task_id:string; status:string; message:string; platform?:string}>();
  const [phoneMessage, setPhoneMessage] = useState<string>();
  const [recordSent, setRecordSent] = useState(false), [sentAt, setSentAt] = useState(dayjs());
  const [analysis, setAnalysis] = useState(preferredAnalysisId || piece?.analysis_id || draft.context.analyses[0]?.id);
  const platform = mobilePlatform(draft.channel, contact?.contact_ref);
  const [phones, setPhones] = useState<Phone[]>([]), [deviceId, setDeviceId] = useState<string>();
  const [phoneLoading, setPhoneLoading] = useState(false), [phoneError, setPhoneError] = useState<string>();
  const [action, setAction] = useState(MOBILE_ACTIONS[platform || ""]?.[0]?.value || "direct_message");
  const mail = draft.channel === "email";
  const calling = draft.channel === "phone";
  const script = useRef<ComponentRef<typeof Input.TextArea>>(null);
  const selectedPhone = phones.find(d => d.id === deviceId);
  const selectedPlatform = mail && selectedPhone ? phoneMailApp(selectedPhone) : platform;
  const unavailable = selectedPhone && phoneUnavailableReason(selectedPhone, selectedPlatform);
  const personal = mail && phones.some(d => d.gmail?.address);
  const previewAction = preview?.payload.mobile_context?.payload;
  const prefill = previewAction?.engine === GMAIL_PREFILL_ENGINE;
  const gmailApp = previewAction?.engine === GMAIL_APP_ENGINE;
  const thunderbird = previewAction?.engine === THUNDERBIRD_ENGINE;
  const legacyPreview = mail && !gmailApp && !thunderbird;
  const legacyPhone = selectedPlatform === "gmail" && selectedPhone?.capabilities?.protocol !== 7;
  const previewBlock = mail && preview?.payload.mode === "mobile"
    ? mailPreviewBlock(phones.find(d => d.id === preview.payload.mobile_context?.device_id), previewAction)
    : undefined;
  const unsupportedNotice = <Alert type="warning" showIcon style={{margin:"8px 0"}}
    message={GMAIL_UNSUPPORTED} description={GMAIL_UNSUPPORTED_DETAIL} />;
  const previewActionLabel = prefill ? "预填邮件" : MOBILE_ACTIONS[platform || ""]?.find(a => a.value === previewAction?.action)?.label;
  const [phoneRevision, setPhoneRevision] = useState(0);
  useEffect(() => { queueMicrotask(() => {setAction(MOBILE_ACTIONS[platform || ""]?.[0]?.value || "direct_message"); setResult(undefined); setPreview(undefined); setIssues([]);}); }, [draft.id, draft.eligibility_id, draft.execution_mode, platform]);
  useEffect(() => {
    if (draft.execution_mode !== "mobile" && !mail) return;
    let active = true;
    const load = () => { setPhoneError(undefined);
    api<Phone[]>("/api/mobile/devices").then(list => {
      if (!active) return;
      const visible = list.filter(d => d.status !== "revoked");
      setPhones(visible);
      // 轮询时原手机消失，保留选择但清空显示，要求本人重选，不能悄悄换用另一台的邮箱。
      setDeviceId(old => mail && old && !visible.some(d => d.id === old) ? old : executionPhoneId(visible, platform, old));
    }).catch(e => { if(active) { setPhones([]); if (!mail) setDeviceId(undefined); setPhoneError(e.message); } }).finally(() => { if(active) setPhoneLoading(false); });
    };
    queueMicrotask(() => {if(active) {setPhoneLoading(true);load();}});
    const timer = setInterval(load, 10000);
    return () => { active = false; clearInterval(timer); };
  }, [draft.execution_mode, mail, platform, phoneRevision]);
  const [form] = Form.useForm();
  const latest = useRef(draft), edits = useRef({body,subject}), dirty = useRef(false), pending = useRef<Promise<Draft> | null>(null);
  useEffect(() => {latest.current = draft;},[draft]);
  useEffect(() => { workingCallback.current?.(draft.id,busy || saving || dirty.current || !!preview || recordSent); }, [draft.id,busy,saving,body,subject,preview,recordSent]);
  useEffect(() => () => workingCallback.current?.(draft.id,false), [draft.id]);
  const update = (d: Draft) => { latest.current = d; onChange(d); };
  const refresh = async () => { const d = await api<Draft>(`/api/communication/drafts/${draft.id}`); update(d); return d; };
  useEffect(() => { if (!dirty.current) { const value = {body:piece?.body_text || "",subject:piece?.subject || ""}; edits.current = value; setBody(value.body); setSubject(value.subject); } }, [piece?.id,piece?.body_text,piece?.subject]);
  const save = async (): Promise<Draft> => {
    if (pending.current) { await pending.current; return save(); }
    if (!dirty.current) return latest.current;
    const value = {...edits.current}, current = latest.current;
    if (!value.body.trim()) throw new Error(current.channel === "phone" ? "请先填写拨打话术" : "请先填写消息正文");
    setSaving(true);
    const request = api<Draft>(`/api/communication/drafts/${current.id}/message`, json({content_id:current.content_id,body_text:value.body,subject:value.subject},"PUT"));
    pending.current = request;
    try { const d = await request; dirty.current = edits.current.body !== value.body || edits.current.subject !== value.subject; update(d); return d; }
    finally { pending.current = null; setSaving(false); }
  };
  useEffect(() => {
    if (!dirty.current || !body.trim()) return;
    const timer = setTimeout(() => { save().catch(e => setError(e.message)); }, 1000);
    return () => clearTimeout(timer);
    // The editor refs serialize saves and protect newer keystrokes from older responses.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [body,subject]);
  useEffect(() => { const guard = (e: BeforeUnloadEvent) => { if (dirty.current || pending.current) { e.preventDefault(); e.returnValue = ""; } }; window.addEventListener("beforeunload",guard); return () => window.removeEventListener("beforeunload",guard); }, []);
  const edit = (changes: Partial<typeof edits.current>) => {
    const next = {...edits.current,...changes};
    edits.current = next;
    dirty.current = !!pending.current || next.body !== (piece?.body_text || "") || next.subject !== (piece?.subject || "");
    setBody(next.body);
    setSubject(next.subject);
    setIssues(old => calling ? displayIssues(old, "phone").filter(x => x !== "请先填写拨打话术") : []);
  };
  const act = async (fn: () => Promise<void>, action = "update") => { if (busy) return; setBusy(true); setOperation(action); setError(undefined); try { await fn(); } catch(e) { setError((e as Error).message); } finally { setBusy(false); setOperation(undefined); } };
  const patch = async (changes: Record<string,unknown>) => { await save(); const d = await api<Draft>(`/api/communication/drafts/${draft.id}`,json(changes,"PATCH")); update(d); setIssues([]); };
  const inspect = async () => {
    if (draft.execution_mode === "mobile" && !deviceId) { setPhoneError("请连接手机并选择执行设备"); return; }
    if (draft.execution_mode === "mobile" && mail) {
      if (!selectedPhone) { setPhoneError("请重新选择执行手机"); return; }
      if (unavailable) return;
    }
    if (dirty.current && !edits.current.body.trim()) {
      setIssues([calling ? "请先填写拨打话术" : "请先填写消息正文"]);
      script.current?.focus();
      return;
    }
    const d = await save();
    setConfirmed(false);
    const p = await api<Preview>(`/api/communication/drafts/${d.id}/preview`,
      json(d.execution_mode === "mobile" ? {device_id:deviceId,action} : {}));
    setIssues(p.issues);
    if (!p.issues.length) setPreview(p);
  };
  const details = displayIssues(issues, draft.channel);
  const issue = nextSendIssue(details, draft.channel, contact);
  const missingScript = calling && details.includes("请先填写拨打话术");
  const afterReview = async () => {
    await refresh();
    setIssues([]);
  };
  const modes = MODES.filter(m => m.value === "manual" || m.value === "mobile" && !!mobilePlatform(draft.channel, contact?.contact_ref) || draft.channel === "email" && m.value === "gmail");
  const actionLabel = draft.execution_mode === "mobile" ? legacyPhone ? "预览手机 Gmail" : "预览手机触达" : draft.execution_mode === "manual" ? draft.channel === "phone" ? "查看拨打准备" : "预览人工触达" : draft.channel === "email" ? "预览邮件" : "预览并发送";
  const generate = async (writing_action = "initial") => {
    await save();
    const latestIdentity = resolveIdentity ? await resolveIdentity() : {sender,optOut};
    const c = await api<{id:string}>(`/api/leads/${draft.lead_id}/outreach-message`,json({analysis_id:analysis || null,eligibility_id:draft.eligibility_id,channel:draft.channel,sender_identity:latestIdentity.sender,opt_out_text:latestIdentity.optOut,
      ...(conversation ? {conversation_draft_id:draft.id,writing_action} : {})}));
    await patch({content_id:c.id});
  };
  return <Card size="small" title={lockedRecipient ? undefined : calling ? "电话号码与话术" : "收件人与消息"} className={lockedRecipient ? "outreach-editor" : undefined} variant={lockedRecipient ? "borderless" : "outlined"}>
    {error && !preview && <Alert type="error" showIcon message={error} style={{marginBottom:12}} />}
    {result ? <>{(result.status === "mobile" || result.status === "mobile_queued") && <MobileTask taskId={result.task_id} platform={result.platform || platform} onChanged={() => { void refresh(); }}
      onStatus={setPhoneMessage} onResolved={message => { if (message) setResult({...result, message}); }} />}<Alert type={result.status === "mobile_queued" && !mail ? "success" : "info"} message={calling && result.status === "manual" ? "话术已确认，请核对号码后手动拨打。" : phoneMessage || result.message} action={<Link href={taskLink({lead:draft.lead_id,task:result.task_id,returnTo})}>查看沟通记录</Link>} />{manual && <div style={{marginTop:16}}><Input.TextArea aria-label={calling ? "已核对的拨打话术" : "人工触达消息"} value={manual.text} readOnly autoSize={{minRows:5,maxRows:14}} /><Space wrap style={{marginTop:12}}><Button onClick={() => navigator.clipboard.writeText(manual.text).catch(() => setError("复制失败，请选择正文手动复制"))}>{calling ? "复制话术" : "复制消息"}</Button>{manual.url && <a href={manual.url} target="_blank" rel="noreferrer">{calling ? "打开拨号器" : draft.channel === "email" ? "打开邮箱客户端" : draft.channel === "whatsapp" ? "打开 WhatsApp 会话" : draft.channel === "contact_form" ? "打开联系表单" : `打开 ${channelLabel(draft.channel,contact?.contact_ref)} 主页`}</a>}<Button type="primary" disabled={busy || readOnly} onClick={() => {setSentAt(dayjs()); setRecordSent(true);}}>{calling ? "通话完成，记录结果" : "已发送，记录结果"}</Button></Space><Typography.Paragraph type="secondary" style={{marginTop:8}}>{calling ? "打开拨号器不会记录通话。请在完成通话后记录结果。" : "复制或打开主页不会标记已发送，请实际发送后再记录。"}</Typography.Paragraph></div>}</> : <>
      <Form layout="vertical">
        {lockedRecipient && conversation ? null : lockedRecipient ? <div className="outreach-recipient" aria-label="当前收件人"><Typography.Text type="secondary">{calling ? "拨打号码" : channelLabel(draft.channel, contact?.contact_ref) + "收件人"}</Typography.Text><Typography.Paragraph strong style={{margin:"6px 0 0",overflowWrap:"anywhere"}}>{contact?.contact_ref || "请从左侧选择联系方式"}</Typography.Paragraph></div> : <Form.Item label={calling ? "拨打号码" : "发给谁"}><Space.Compact style={{width:"100%"}}><Select aria-label="收件人" placeholder="选择联系方式" style={{flex:1,minWidth:0,width:0}} value={draft.eligibility_id || undefined} disabled={busy || readOnly} options={draft.context.contacts.filter(c => c.channel === draft.channel).sort((a,b) => contactRank(a.recommendation)-contactRank(b.recommendation)).map(c => {
          const restriction = contactRestriction(c, leadSuppressed);
          return {value:c.id, disabled:!!restriction || !c.contact_ref?.trim(), label:`${c.contact_ref || "未填写"}${c.recommendation?.owner ? ` · ${c.recommendation.owner}` : ""}${restriction ? ` · ${restriction}` : ""}`};
        })} onChange={id => act(() => patch({eligibility_id:id}))} /><Button disabled={busy || readOnly} onClick={() => setSection(["contact"])}>添加</Button></Space.Compact></Form.Item>}
        {mail ? <Form.Item label="发件方式">
          <Radio.Group aria-label="发件方式" value={draft.execution_mode} disabled={busy || readOnly}
            onChange={e => act(() => patch({execution_mode:e.target.value}))}
            options={[{value:"mobile",label:"手机邮件"},{value:"manual",label:"人工记录"},{value:"gmail",label:"Gmail 接口",disabled:personal}]} />
          {personal && draft.execution_mode === "gmail" && <Typography.Paragraph type="warning">上次使用了本人的手机邮箱，请选择手机邮件并重新预览。</Typography.Paragraph>}
        </Form.Item> : !!platform ? <Form.Item label="触达方式"><Radio.Group aria-label="触达方式" value={draft.execution_mode} disabled={busy || readOnly} onChange={e => act(() => patch({execution_mode:e.target.value}))} options={[{value:"mobile",label:"手机触达"},{value:"manual",label:"人工触达"}, ...(draft.execution_mode === "social" ? [{value:"social",label:"已连接 API 会话"}] : [])]} />{draft.execution_mode === "manual" && <Typography.Paragraph type="secondary" style={{margin:"8px 0 0"}}>复制消息，打开对方主页后自行粘贴发送。不需要连接手机或配置社媒 API。</Typography.Paragraph>}</Form.Item> : null}
        {draft.execution_mode === "mobile" && <Form.Item label={`通过手机 ${MOBILE_LABELS[selectedPlatform || ""] || "社媒"} 联系`}>
          <div style={{display:"flex", flexWrap:"wrap", gap:8}}>
            <Select aria-label="执行手机" placeholder="选择已绑定手机" value={selectedPhone?.id} loading={phoneLoading}
              disabled={busy || readOnly} style={{width:mail ? 340 : 260}} onChange={setDeviceId}
              options={phones.map(d => {
                const app = mail ? phoneMailApp(d) : platform;
                const reason = phoneUnavailableReason(d, app);
                const status = mail && gmailAutoSendUnsupported(d) ? "不支持自动发送"
                  : reason ? !d.online ? "离线" : reason.startsWith("未安装") ? "未安装" : "待就绪"
                  : mail && d.capabilities?.unlocked !== false ? "已就绪" : phoneStatusLabel(d);
                return {value:d.id, disabled:mail && !canChooseMailPhone(d, personal),
                  label:[d.label, mail && app && MOBILE_LABELS[app], status].filter(Boolean).join(" · ")};
              })} />
            <Button disabled={phoneLoading || busy} onClick={() => setPhoneRevision(v => v+1)}>刷新手机</Button>
            {(MOBILE_ACTIONS[platform || ""]?.length || 0) > 1 && <Select aria-label="手机联系动作" value={action}
              options={MOBILE_ACTIONS[platform || ""]} style={{width:240}} disabled={busy || readOnly} onChange={setAction} />}
          </div>
          {mail && selectedPhone && !unavailable && <Typography.Paragraph style={{margin:"8px 0 0",overflowWrap:"anywhere"}}>
            {selectedPlatform === "thunderbird"
              ? "使用 Thunderbird 当前账号。请先在手机上选好工作账号。"
              : !legacyPhone ? "使用 Gmail 当前登录账号。网页确认后，手机自动发送并回填结果。"
              : supportsGmailPrefill(selectedPhone)
              ? "手机助手会打开 Gmail 并预填邮件。请在手机上核对发件账号和内容，再点「发送」。"
              : selectedPhone.gmail?.address ? `手机 Gmail · ${selectedPhone.gmail.address} · ${selectedPhone.label}` : "使用 Gmail 当前登录账号，发送前自动核对发件地址。"}
          </Typography.Paragraph>}
          {mail && !phoneLoading && !phoneError && deviceId && !selectedPhone && !!phones.length &&
            <Typography.Paragraph type="warning">原手机已不可用，请重新选择执行手机。</Typography.Paragraph>}
          {phoneError && <Typography.Paragraph type="danger">{phoneError}</Typography.Paragraph>}
          {unavailable === GMAIL_UNSUPPORTED ? unsupportedNotice : unavailable && <Typography.Paragraph type="warning" style={{margin:"8px 0"}}>{unavailable}。手机状态每 10 秒自动更新。<Link href="/devices">查看我的手机</Link></Typography.Paragraph>}
          {!phoneLoading && !phones.length && <Typography.Paragraph type="secondary">尚未找到当前账号绑定的手机。<Link href="/devices">配对或管理手机</Link></Typography.Paragraph>}
        </Form.Item>}
        {draft.channel === "email" && <Form.Item label="主题"><Input aria-label="邮件主题" value={subject} disabled={!canWrite || busy} maxLength={200} onChange={e => edit({subject:e.target.value})} /></Form.Item>}
        {conversation && !calling && <Select<string> aria-label="常用短语" placeholder="插入常用短语" value={undefined} style={{width:170,marginBottom:8}} options={QUICK_REPLIES} disabled={!canWrite || busy || !!body.trim()} onChange={value => {
          if(edits.current.body.trim()) return;
          edit({body:value});
        }} />}
        <Form.Item label={calling ? "拨打话术" : "消息正文"}>
          <Input.TextArea ref={script} aria-label={calling ? "拨打话术" : "文案内容"} value={body} rows={conversation ? 4 : 9}
            disabled={!canWrite || busy}
            placeholder={calling ? "写下开场白、来电目的和想询问的问题，或用 AI 起草话术" : conversation ? "直接填写消息，或让 AI 根据当前会话起草" : "直接填写消息，或让 AI 根据门店和菜单资料起草"}
            onChange={e => edit({body:e.target.value})} />
        </Form.Item>
      </Form>
      <Collapse ghost size="small" style={{marginBottom:8}} items={[{key:"identity",label:calling ? "查看我方身份与官网" : "查看发件署名与官网",children:<><Typography.Paragraph style={{whiteSpace:"pre-wrap"}}>{sender || "尚未配置署名"}</Typography.Paragraph><Typography.Paragraph type="secondary">署名来自个人账号和公司资料，不由 AI 自动改名。个人职务留空会沿用公司默认职务。</Typography.Paragraph><Space><Link href="/account">修改我的署名</Link>{me?.role === "admin" && <Link href="/settings?section=profile">修改品牌与官网</Link>}</Space></>}]} />
      <Space wrap style={{display:"flex",marginBottom:16}}><Button loading={busy && operation === "ai"} disabled={!canWrite || busy || !sender.trim() || !optOut.trim()} onClick={() => act(() => generate(conversation ? "followup" : "initial"), "ai")}>{calling ? "AI 起草话术" : conversation ? "AI 起草跟进" : piece ? "AI 重新起草" : "AI 起草消息"}</Button>{conversation && <Select aria-label="AI 写作操作" placeholder="更多 AI 写作" value={undefined} disabled={!canWrite || busy || !sender.trim() || !optOut.trim()} style={{width:160}} options={[{value:"initial",label:"AI 首次介绍"},{value:"reply",label:"AI 回复客户"},{value:"shorten",label:"AI 缩短草稿"}]} onChange={value => act(() => generate(value), "ai")} />}<Typography.Text type="secondary">{saving ? "正在保存…" : body !== (piece?.body_text || "") || subject !== (piece?.subject || "") ? "修改尚未保存" : piece ? "草稿已保存" : calling ? "仅准备话术，不自动拨号" : "可直接填写消息"}</Typography.Text>{(!sender.trim() || !optOut.trim()) && <Link href="/account">完善发件署名</Link>}</Space>
      {issue && <Alert type="warning" showIcon message={issue.title} description={<>
        <Space wrap style={{marginTop:6}}>
          {issue.action === "settings" && (draft.execution_mode === "mobile" ? <Link href="/devices">查看我的手机</Link> : <Link href="/settings?section=gmail">检查发件邮箱</Link>)}
          {issue.action === "contact" && (lockedRecipient
            ? conversation ? <Link href={`/leads/${draft.lead_id}?section=contacts`}>查看门店联系方式</Link>
              : <a href="#customer-contacts">重新选择联系方式</a>
            : <Button onClick={() => setSection(["contact"])}>查找或添加联系方式</Button>)}
          {missingScript && issue.action !== "none" && <Button size="small" onClick={() => script.current?.focus()}>
            {issue.action === "message" ? "填写话术" : "请先填写拨打话术"}
          </Button>}
        </Space>
        {(details.length > 1 || details[0] !== issue.title) &&
          <Collapse ghost size="small" items={[{key:"details",label:"查看检查详情",children:<ul>{details.map(x => <li key={x}>{x}</li>)}</ul>}]} />}
      </>} style={{marginBottom:12}} />}
      <Space wrap style={{display:"flex",marginBottom:16}}><Button type="primary" aria-label={actionLabel} loading={busy && operation === "preview"} disabled={readOnly || busy || (mail && draft.execution_mode === "mobile" && (!selectedPhone || !!unavailable))} onClick={() => act(inspect, "preview")}>{busy && operation === "preview" ? "正在准备…" : actionLabel}</Button><Button disabled={busy || readOnly} onClick={() => act(() => patch({queued:!draft.queued}))}>{draft.queued ? "移出准备待办" : "稍后处理"}</Button>{draft.queued && <Link href={taskLink({lead:draft.lead_id,returnTo})}>查看待办</Link>}</Space>
      <Collapse size="small" activeKey={section} onChange={keys => setSection(typeof keys === "string" ? [keys] : keys)} items={[
        {key:"options",label:`更多选项 · ${draft.execution_mode === "gmail" ? "Gmail 接口" : draft.execution_mode === "social" ? "Meta API（已停用）" : draft.execution_mode === "mobile" ? mail ? "手机邮件" : "手机执行" : "人工联系"}`,children:<Space wrap>
          {!platform && <Select aria-label="执行方式" value={draft.execution_mode} options={modes} disabled={busy || readOnly} style={{width:200}} onChange={execution_mode => act(() => patch({execution_mode}))} />}
          <Select aria-label="负责人" value={draft.assigned_to || undefined} options={assignees.map(a => ({value:a.username,label:a.display_name || a.username}))} disabled={busy || readOnly} style={{width:150}} onChange={assigned_to => act(() => patch({assigned_to}))} />
          <DatePicker showTime placeholder="跟进提醒" value={draft.follow_up_at ? dayjs(draft.follow_up_at) : null} onChange={v => act(() => patch({follow_up_at:v?.toISOString() || null}))} />
          <Select aria-label="引用菜单" allowClear placeholder="无菜单，询问菜单或负责人" value={analysis} style={{width:260}} options={draft.context.analyses.map(a => ({value:a.id,label:`${a.label || "菜单"} v${a.version}`}))} onChange={setAnalysis} />
          {onViewMenus && <Button onClick={() => act(async () => { await save(); onViewMenus(); })}>查看菜单</Button>}
          <Select aria-label="历史消息" placeholder="选择历史消息" value={draft.content_id || undefined} style={{width:220}} options={draft.context.contents.map(c => ({value:c.id,label:`v${c.version} · ${c.subject || "消息"}`}))} onChange={content_id => act(() => patch({content_id}))} />
        </Space>},
        {key:"contact",label:"联系方式与检查详情",children:<>
          {contact && <ChannelConditions leadId={draft.lead_id} contactId={contact.id} contact={contact.contact_ref} busy={busy || readOnly} onChanged={afterReview} />}
          {!lockedRecipient && <><Button disabled={busy || readOnly} onClick={() => act(async () => { await api(`/api/leads/${draft.lead_id}/contact-review`,{method:"POST"}); await refresh(); })}>查找联系方式</Button>
          <Form form={form} layout="vertical" onFinish={v => act(async () => { await api(`/api/leads/${draft.lead_id}/contacts`,json({items:[{channel:draft.channel,...v}]})); const d=await refresh(); const c=d.context.contacts.find(c => c.channel===d.channel && c.contact_ref?.toLowerCase()===v.contact_ref.trim().toLowerCase()); if(c) await patch({eligibility_id:c.id}); setSection([]); })}>
            <Form.Item name="contact_ref" label="联系值" rules={[{required:true}]}><Input /></Form.Item><Form.Item name="contact_source" label="来源"><Input /></Form.Item><Button htmlType="submit" disabled={busy || readOnly}>添加并选择</Button>
          </Form></>}
        </>},
        ...(piece?.rationale ? [{key:"evidence",label:"AI 起草依据",children:<><p>{piece.rationale}</p>{piece.missing?.map(x => <p key={x}>{x}</p>)}</>}] : []),
      ]} />
    </>}
    <Modal title={calling ? "记录人工拨打" : "记录人工发送"} open={recordSent} onCancel={() => {if(!busy) setRecordSent(false);}} okText={calling ? "确认已完成通话" : "确认已实际发送"} cancelText={calling ? "取消" : "还未发送"} confirmLoading={busy} onOk={() => act(async () => { await api(`/api/tasks/${result!.task_id}/sent`,json({sent_at:sentAt.toISOString(),notes:calling ? "用户确认已完成通话" : "用户在触达编辑区确认已人工发送"})); setRecordSent(false); setManual(undefined); setResult({...result!,status:"sent_manual",message:calling ? "已记录通话，可在沟通记录中查看" : "已记录人工发送，可在沟通记录查看回复与跟进"}); await onResultChange?.({...result!,status:"sent_manual",message:calling ? "已记录通话" : "已记录人工发送"}); })}>
      {error && <Alert type="error" showIcon message={error} />}<p>{calling ? `请确认已完成通话 ${contact?.contact_ref}。` : `确认你已向 ${contact?.contact_ref} 实际发送了这条消息。`}</p><DatePicker aria-label={calling ? "实际拨打时间" : "人工发送时间"} showTime value={sentAt} allowClear={false} onChange={value => {if(value) setSentAt(value);}} />
    </Modal>
    {draft.execution_mode === "mobile" && action === "public_comment" && <Alert showIcon type="warning" message="本次将发布公开作品留言" description="内容会对外显示；请核对正文。不会将私信失败自动改为留言。" />}
    <Modal title={calling ? "确认拨打准备" : preview?.payload.mode === "mobile" ? legacyPreview ? "确认手机 Gmail 邮件" : "确认手机触达" : preview?.payload.mode === "manual" ? "确认联系内容" : "确认发送"} open={!!preview} width={720} onCancel={() => { if(!busy) setPreview(undefined); }} styles={{body:{maxHeight:"65vh",overflowY:"auto"}}} footer={<Button type="primary" disabled={!confirmed || busy || !!previewBlock} loading={busy} onClick={() => act(async () => { const r=await api<{task_id:string;status:string;message:string}>(`/api/communication/drafts/${draft.id}/confirm`,json({preview_hash:preview!.preview_hash,confirmed:true,...(preview!.payload.mobile_context ? {device_id:preview!.payload.mobile_context.device_id,action:preview!.payload.mobile_context.payload.action} : {})})); setPhoneMessage(undefined); setResult({...r, platform:mail ? confirmedMailApp(previewAction?.engine) : platform}); setPreview(undefined); await onResultChange?.(r); if(r.status === "manual") setManual(await api(`/api/communication/tasks/${r.task_id}/manual-open`,{method:"POST"})); })}>{prefill ? "交给手机预填" : calling ? "确认并准备拨打" : preview?.payload.mode === "mobile" ? legacyPreview ? "确认并交给手机 Gmail" : "确认并交给手机" : preview?.payload.mode === "manual" ? "确认并准备联系" : "确认发送"}</Button>}>
      {error && <Alert type="error" showIcon message={error} style={{marginBottom:12}} />}
      {preview && <>
        {previewBlock === GMAIL_UNSUPPORTED ? unsupportedNotice : previewBlock
          ? <Alert type="warning" showIcon style={{marginBottom:12}} message={previewBlock} />
          : prefill ? <Alert type="info" showIcon style={{marginBottom:12}}
          message="请在手机 Gmail 中手动发送"
          description="确认后仅预填邮件。请在 Gmail 核对发件账号、收件人、主题和正文，再点「发送」。处理完毕后回网页记录结果。"
        /> : thunderbird ? <Typography.Paragraph type="secondary">
          请先在 Thunderbird 选好工作账号。确认后，手机助手核对收件人和邮件内容，只尝试发送一次。「已提交发送」仅代表手机已向应用提交发送操作。
        </Typography.Paragraph> : gmailApp ? <Typography.Paragraph type="secondary">
          请先在手机 Gmail 选好发件账号。确认后，手机会自动发送这封邮件并回填结果。
        </Typography.Paragraph> : previewAction?.action === "send_email" && <Typography.Paragraph type="secondary">
          {previewAction.sender_mode === "current_app" && !previewAction.binding_revision
            ? "请确认 Gmail 已切到本人的工作邮箱。首次执行时会自动核对并记住发件地址。"
            : "手机会核对发件地址，账号不一致时停止本次发送。"}
          请在 Gmail 已发送和发件箱核对结果。
        </Typography.Paragraph>}
        {previewAction?.action === "public_comment" && <Alert type="warning" showIcon message="本次发布公开作品留言，内容会对外显示" style={{marginBottom:12}} />}
        {calling ? <Typography.Paragraph>确认后可手动打开拨号器，系统不会自动拨打。</Typography.Paragraph>
          : <Typography.Paragraph>发件账号：{thunderbird ? "Thunderbird 当前账号" : prefill ? "以手机 Gmail 写信页为准" : gmailApp ? "Gmail 当前登录账号" : previewAction?.sender || preview.payload.from || "人工联系"}</Typography.Paragraph>}
        {preview.payload.mobile_context && <Typography.Paragraph>执行手机：{preview.payload.mobile_context.device_label} · {thunderbird && "Thunderbird · "}{previewActionLabel}</Typography.Paragraph>}
        <Typography.Paragraph strong>{calling ? "拨打号码" : "收件人"}：{preview.payload.to}</Typography.Paragraph>
        {preview.payload.subject && <Typography.Paragraph strong>主题：{preview.payload.subject}</Typography.Paragraph>}
        <Typography.Paragraph style={{whiteSpace:"pre-wrap"}}>{preview.payload.body}</Typography.Paragraph>
        <Checkbox disabled={!!previewBlock} checked={confirmed} onChange={e => setConfirmed(e.target.checked)}>
          {prefill ? "我已核对收件人和完整内容，确认交给手机预填" : calling ? "我已核对电话号码和拨打话术" : <>我已核对收件人和完整内容，确认{preview.payload.mode === "manual" ? "用于本次联系" : "发送"}</>}
        </Checkbox>
      </>}
    </Modal>
  </Card>;
}
