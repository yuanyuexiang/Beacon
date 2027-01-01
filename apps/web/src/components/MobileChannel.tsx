"use client";
import { afterCommit } from "@/lib/after-commit";
import {
  canTakeOver, confirmedMailApp, type ExecutionPhone, isMobileMail, THUNDERBIRD_ENGINE, GMAIL_APP_ENGINE, GMAIL_PREFILL_ENGINE, gmailDraftOpened, mobileMailStatus, MOBILE_ACTIONS, MOBILE_LABELS,
  gmailAutoSendUnsupported, GMAIL_UNSUPPORTED_DETAIL, mobileQueueMessage, pairingAddress, pairingServer, phoneAccounts, phoneStatusLabel, resultHelp, thunderbirdConfirmation,
} from "@/lib/mobile-channels";
import { Alert, Button, Card, Drawer, Empty, Image, Input, Modal, Popconfirm, QRCode, Select, Space, Table, Tag, Typography } from "antd";
import { useCallback, useEffect, useState } from "react";
import { api, json } from "@/lib/api";
import { useOperator } from "@/lib/auth";

type Hold = { gmail_review_required?: boolean; engine?: string; reason_code?: string | null; id: string; task_id: string; status: "claimed" | "sending" | "unknown"; wait_seconds: number; channel?: string; lead_name?: string };
type Device = ExecutionPhone & { reviews?: Hold[]; hold?: Hold | null; account: string | null; last_seen_at: string | null };
type Job = { manually_resolved?: boolean; device_id?: string; verified_sender?: string | null; hold?: Hold | null; engine?: string; agent_history?: {step:number;action:string;detail:string;model?:string}[]; alternate_contact?: {channel:string;label:string;source:string;target?:string | null}; reason_code?: string; screenshot_url?: string | null; navigation_history?: string[]; id: string; status: string; error: string | null; finished_at: string | null; snapshot: { engine?: string; subject?: string; channel?: string; action?: string; target: string; sender: string; body: string; lead_name: string } };
const labels: Record<string, string> = { paired: "待运行检查", ready: "已就绪", revoked: "已解除", queued: "等待手机领取", claimed: "手机正在准备", sending: "发送中", sent: "已发送", unknown: "结果待核对", failed: "执行失败", cancelled: "已取消", needs_action: "需要手机处理", unavailable: "已完成 · 不可联系", request_submitted: "请求已提交，等待接受" };

export default function MobileDevices() {
  const { me } = useOperator();
  const writable = !!me && ["admin", "director", "member"].includes(me.role);
  const [resolved, setResolved] = useState<string>();
  const [devices, setDevices] = useState<Device[]>([]);
  const [pairing, setPairing] = useState<{ code: string; expires_at: string; owner: string; server?: string }>();
  const [server, setServer] = useState("");
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string>();
  const [now, setNow] = useState(() => Date.now());
  const refresh = useCallback(async () => { try { setDevices(await api<Device[]>("/api/mobile/devices")); setError(undefined); } catch (e) { setError(String(e)); } }, []);
  useEffect(() => afterCommit(() => { void refresh(); const timer = setInterval(() => void refresh(), 15000); const onFocus = () => void refresh(); window.addEventListener("focus", onFocus); return () => {clearInterval(timer); window.removeEventListener("focus", onFocus);}; }), [refresh]);
  useEffect(() => { if (!pairing) return; const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, [pairing]);
  useEffect(() => afterCommit(() => {
    if (!pairing) return;
    setServer(current => pairingAddress(current, localStorage.getItem("beacon-mobile-server"), window.location.origin, pairing.server));
  }), [pairing]);
  let address = "";
  try { address = pairingServer(server); } catch { /* Wait for the reachable address. */ }
  async function action(key: string, fn: () => Promise<void>) { setBusy(old => ({ ...old, [key]: true })); try { await fn(); setError(undefined); } catch (e) { setError(String(e)); } finally { setBusy(old => ({ ...old, [key]: false })); } }
  return <Card title="手机设备" extra={<Button loading={busy.refresh} onClick={() => action("refresh", refresh)}>刷新手机</Button>}>
    <Typography.Paragraph>设备显示「在线 · 执行就绪」后会自动领取已确认的任务。请让手机保持联网和解锁。</Typography.Paragraph>
    {error && <Alert type="error" message={error} />}
    {resolved && <Alert type="success" showIcon closable onClose={() => setResolved(undefined)} message={resolved} />}
    {devices.map(d => {
      const reviews = d.reviews ?? (d.hold?.status === "unknown" ? [d.hold] : []);
      if (!reviews.length) return null;
      return <Alert key={d.id} type="warning" showIcon style={{ marginBottom: 12 }}
        message={`${d.label} · ${reviews.length} 条消息待核对`}
        description={<>
          {reviews.some(item => item.gmail_review_required)
            ? <div>请核对手机 Gmail 的已发送、发件箱和草稿。核对前，这台手机的后续邮件会等待，其他渠道可继续工作。</div>
            : reviews.some(item => item.channel === "thunderbird")
              ? <div>请在每封邮件原来的应用中核对已发送、发件箱和草稿，核实前请勿重发。其他任务可以继续执行。</div>
            : reviews.some(item => item.channel === "gmail")
              ? <div>请核对手机 Gmail 的已发送、发件箱和草稿，核实前请勿重发。其他任务可以继续执行。</div>
              : <div>其他任务可以继续执行。请核实实际聊天，避免重复发送原消息。</div>}
          <div style={{ maxHeight: 210, overflowY: "auto" }}>
            {reviews.map(item => <div key={item.id} style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", marginTop: 8 }}>
              <span>{item.lead_name || "客户"} · {MOBILE_LABELS[item.channel || "whatsapp"] || item.channel}</span>
              <MobileTask taskId={item.task_id} platform={item.channel} fromDevice
                onChanged={() => { void refresh(); }} onResolved={message => setResolved(message || "已保存核对结果。其他任务可以继续执行。")} />
            </div>)}
          </div>
        </>} />;
    })}
    <Typography.Paragraph type="secondary">
      请在手机上的 Thunderbird、WhatsApp 等应用中选好工作账号。网页确认后，手机助手会在支持的渠道自动执行并回填结果。
      {devices.some(d => d.status !== "revoked" && d.capabilities?.protocol === 6) &&
        "1.0.9 版 Gmail 任务仅预填，仍需手动发送和登记。"}
    </Typography.Paragraph>
    {writable && <Button type="primary" loading={busy.pair} onClick={() => action("pair", async () => setPairing(await api("/api/mobile/pairing", json({}))))}>绑定新手机</Button>}
    {pairing && <Card size="small" style={{ marginTop: 12 }} title="用 Beacon 手机助手扫码配对">
      <Space align="start" wrap size="large">
        {address ? <QRCode value={JSON.stringify({ type: "beacon-pair", version: 1, server: address, code: pairing.code, owner: pairing.owner || me?.username, expires_at: pairing.expires_at })} size={200}
          status={Date.parse(pairing.expires_at) <= now ? "expired" : "active"} onRefresh={() => action("pair", async () => setPairing(await api("/api/mobile/pairing", json({}))))} /> : <Empty description="先填写手机可访问的服务器地址" />}
        <div><p>手机打开“设备与账号” → “扫码配对”，扫描后确认绑定。</p>
          <p>绑定账号：{pairing.owner || me?.username}</p>
          <p>服务器：<Typography.Text copyable>{address}</Typography.Text></p>
          <p>手机访问地址（修改后二维码同步更新）：</p><Input aria-label="手机访问地址" value={server} placeholder="http://192.168.1.100:8000" onChange={e => { setServer(e.target.value); localStorage.setItem("beacon-mobile-server", e.target.value); }} />
          {!address && <p>本地请填写电脑局域网 IP 和端口，手机与电脑连接同一网络。</p>}
          {pairing.server && server !== pairing.server && <p><Button onClick={() => { const next = pairingServer(pairing.server!); setServer(next); localStorage.setItem("beacon-mobile-server", next); }}>使用服务器推荐地址</Button> <Typography.Text type="secondary">{pairing.server}</Typography.Text></p>}
          <p>局域网不使用 localhost 或 127.0.0.1；USB 转发仅为调试备用。</p>
          <p>手动配对码：<Typography.Text copyable>{pairing.code}</Typography.Text></p>
          <Typography.Text type="secondary">{Date.parse(pairing.expires_at) <= now ? "已过期，请刷新二维码" : `剩余 ${Math.max(0, Math.ceil((Date.parse(pairing.expires_at) - now) / 1000))} 秒，仅可使用一次。`}</Typography.Text>
          <p><Button loading={busy.pair} onClick={() => action("pair", async () => setPairing(await api("/api/mobile/pairing", json({}))))}>刷新配对码</Button></p>
        </div>
      </Space>
    </Card>}
    <Table rowKey="id" dataSource={devices} pagination={false} style={{ marginTop: 16 }} locale={{ emptyText: <Empty description="尚未绑定手机" /> }} columns={[
      { title: "手机", dataIndex: "label" }, { title: "本方渠道账号", render: (_, d) => <Space direction="vertical">
        {phoneAccounts(d).map(({platform, label, account}) =>
          platform === "gmail" && gmailAutoSendUnsupported(d)
            ? <Alert key={platform} type="warning" showIcon message={account} description={GMAIL_UNSUPPORTED_DETAIL} />
            : <span key={platform} style={{ overflowWrap: "anywhere" }}>{label} · {account}</span>)}</Space> },
      { title: "状态", render: (_, d) => <Space direction="vertical"><Tag>{d.hold ? mobileMailStatus(d.hold.engine, d.hold.status, d.hold.reason_code) || labels[d.hold.status] : phoneStatusLabel(d)}</Tag><small>{d.last_seen_at ? `最近连接 ${new Date(d.last_seen_at).toLocaleString("zh-CN")}` : "尚未连接"}</small></Space> },
      { title: "操作", render: (_, d) => writable && <Space wrap>{d.status !== "revoked" && <Button danger loading={busy[d.id]} onClick={() => action(d.id, async () => { await api(`/api/mobile/devices/${d.id}/revoke`, json({})); await refresh(); })}>解除绑定</Button>}<Popconfirm title="从列表删除这台手机？" description="同时解除绑定，历史任务和发送记录会保留。未开始的任务取消，已开始的需核对结果。" okText="删除设备" cancelText="取消" onConfirm={() => action(`delete:${d.id}`, async () => { await api(`/api/mobile/devices/${d.id}`, {method:"DELETE"}); await refresh(); })}><Button danger loading={busy[`delete:${d.id}`]}>删除</Button></Popconfirm></Space> },
    ]} />
  </Card>;
}

export function MobileTask({ taskId, onChanged, platform = "whatsapp", fromDevice, onResolved, onStatus }: {
  taskId: string; onChanged: () => void; platform?: string; fromDevice?: boolean; onResolved?: (message?: string) => void;
  onStatus?: (message: string) => void;
}) {
  const { me } = useOperator();
  const writable = !!me && ["admin", "director", "member"].includes(me.role);
  const [open, setOpen] = useState(false);
  const [devices, setDevices] = useState<Device[]>([]);
  const [device, setDevice] = useState<string>();
  const [contactAction, setContactAction] = useState(MOBILE_ACTIONS[platform]?.[0]?.value || "direct_message");
  const supports = useCallback((d: Device) => d.status === "ready" && d.online && ((d.capabilities?.protocol || 1) >= 2 ? d.capabilities?.installed?.includes(platform) : platform === "whatsapp"), [platform]);

  const [transfer, setTransfer] = useState(false);
  const [alternateValue, setAlternateValue] = useState("");
  const [reason, setReason] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [preview, setPreview] = useState<{ preview_hash: string; payload: Job["snapshot"] }>();
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string>();
  useEffect(() => afterCommit(() => { setContactAction(MOBILE_ACTIONS[platform]?.[0]?.value || "direct_message"); setDevice(undefined); setPreview(undefined); }), [platform, taskId]);
  const review = job?.hold?.status === "unknown" || job?.status === "unknown";
  const wait = job?.hold?.wait_seconds ?? 0;
  const prefill = job?.snapshot.engine === GMAIL_PREFILL_ENGINE;
  const gmailApp = job?.snapshot.engine === GMAIL_APP_ENGINE;
  const thunderbird = job?.snapshot.engine === THUNDERBIRD_ENGINE;
  const mail = isMobileMail(platform) || isMobileMail(job?.snapshot.channel) || thunderbird || gmailApp || prefill;
  const executionApp = mail && job ? confirmedMailApp(job.snapshot.engine) : platform;
  const appLabel = MOBILE_LABELS[executionApp] || executionApp;
  const sentByGmail = gmailApp && job.status === "sent" && job.reason_code === "gmail_sent_confirmed";
  const confirmation = job && !review
    ? thunderbirdConfirmation(job.snapshot.engine, job.status, job.reason_code, job.manually_resolved)
    : undefined;
  const queuedPhone = devices.find(d => d.id === job?.device_id);
  const previousGmail = executionApp === "gmail" && !gmailAutoSendUnsupported(queuedPhone) && queuedPhone?.reviews?.some(item => item.gmail_review_required);
  const mailStatus = job && mobileMailStatus(job.snapshot.engine, review ? "unknown" : job.status, job.reason_code);
  useEffect(() => {
    if (!(gmailApp || thunderbird) || !onStatus || job.status === "queued") return;
    const label = mailStatus || labels[job.status] || job.status;
    onStatus(review && !thunderbird ? `结果待核对，请先检查手机 ${appLabel}，切勿重发。` : `手机 ${appLabel} · ${label}`);
  }, [appLabel, gmailApp, thunderbird, job?.status, mailStatus, onStatus, review]);
  const opened = job && gmailDraftOpened(job.snapshot.engine, job.status, job.reason_code);
  // 历史任务是否已交给 Gmail 取决于回执，是否阻塞新邮件只取决于当前设备的服务端状态。
  const gmailWaiting = prefill && job.hold?.gmail_review_required === true;
  const refresh = useCallback(async () => { setJob(await api<Job | null>(`/api/mobile/tasks/${taskId}`)); }, [taskId]);
  // 编辑器在抽屉关闭时也显示最新回执。只查询刚确认的任务，已结束或转人工核对后停止。
  const awaitingReceipt = !job || (!review && ["queued", "claimed", "sending"].includes(job.status));
  useEffect(() => {
    if (open || !onStatus || !isMobileMail(platform) || !awaitingReceipt) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const latest = await api<Job | null>(`/api/mobile/tasks/${taskId}`);
        if (!active || !latest) return;
        setJob(latest);
      } catch { /* 保留上次结果，只重查回执。 */ }
      if (active) timer = setTimeout(poll, 3000);
    };
    timer = setTimeout(poll, 3000);
    return () => { active = false; clearTimeout(timer); };
  }, [awaitingReceipt, onStatus, open, platform, taskId]);
  const loadDevices = useCallback(async () => {
    if (fromDevice) return;
    const rows = await api<Device[]>("/api/mobile/devices"); setDevices(rows);
    const available = rows.filter(supports);
    setDevice(current => current && available.some(d => d.id === current) ? current : available.length === 1 ? available[0].id : undefined);
  }, [supports, fromDevice]);
  useEffect(() => { if (!open) return; const timer = setInterval(() => { void Promise.all([refresh(), loadDevices()]).catch(e => setError(String(e))); }, 5000); return () => clearInterval(timer); }, [open, refresh, loadDevices]);
  async function act(key: string, fn: () => Promise<void>) { setBusy(old => ({ ...old, [key]: true })); setError(undefined); try { await fn(); } catch (e) { setError(String(e)); } finally { setBusy(old => ({ ...old, [key]: false })); } }
  return <><Button onClick={() => { setOpen(true); setReason(""); setPreview(undefined); void act("load", async () => { await Promise.all([loadDevices(), refresh()]); }); }}>{fromDevice ? "查看并核对" : "手机执行／查看结果"}</Button>
    <Modal title="转用其他联系渠道" zIndex={1200} open={transfer} onCancel={() => setTransfer(false)} okText="保存并准备消息" confirmLoading={busy.transfer} onOk={() => act("transfer", async () => {
      const result = await api<{lead_id:string;contact_id:string}>(`/api/mobile/tasks/${taskId}/alternate`, json({contact_ref:alternateValue}));
      window.location.assign(`/leads/${result.lead_id}?contact=${result.contact_id}&section=contacts`);
    })}>
      {error && <Alert type="error" message={error} />}<p>{MOBILE_LABELS[job?.alternate_contact?.channel || ""] || job?.alternate_contact?.channel} 联系方式</p>
      <Input aria-label="其他渠道联系方式" value={alternateValue} onChange={e => setAlternateValue(e.target.value)} placeholder="完整国际电话号码、邮箱或主页链接" />
      <p>页面未显示具体号码时可自行填写。保存后进入消息准备，不会直接发送。</p>
    </Modal>
    <Drawer title={`${appLabel} 手机执行`} open={open} onClose={() => setOpen(false)} width={620}>
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
      {job ? <><Tag color={review || job.status === "failed" ? "orange" : ["sent", "submitted"].includes(job.status) ? "green" : "blue"}>{mailStatus || (review ? labels.unknown : labels[job.status] || job.status)}</Tag>
        {opened && <Typography.Paragraph style={{marginTop:12}}>
          {gmailWaiting
            ? <><strong>请先在手机处理这封邮件。</strong>核对 Gmail 写信页的发件账号、收件人、主题和正文，再手动点「发送」。如已操作，请直接核对结果，切勿重发。</>
            : "这封旧版邮件仅预填，未自动发送。请核对当时的实际发送结果，核实前请勿重发。"}
        </Typography.Paragraph>}
        {sentByGmail && <p>手机已确认 {appLabel} 发送成功。</p>}
        {confirmation && <>
          <p>{confirmation.detail}</p>
          <Typography.Paragraph type="secondary">{job.status === "submitted"
            ? "邮件已提交给 Thunderbird。此结果无法确认邮件服务器是否已接收，或收件人是否已收到。"
            : "收件人是否收到或已读仍需另行确认。"}</Typography.Paragraph>
        </>}
        {job.error && !opened && !sentByGmail && (!confirmation || job.manually_resolved) && <p>{job.error}</p>}
        {!mail && <>{job.engine === "ai-agent-v1" && <Tag color="blue">AI 执行</Tag>}{!!job.agent_history?.length && <details><summary>AI 执行过程 · {job.agent_history.length} 步</summary><ol>{job.agent_history.map(step => <li key={step.step}>{step.detail} <Typography.Text type="secondary">{step.model}</Typography.Text></li>)}</ol></details>}{job.alternate_contact && <Alert style={{marginTop:12}} type="info" showIcon message={`发现其他联系入口：${MOBILE_LABELS[job.alternate_contact.channel] || job.alternate_contact.channel}`} description={<span>本次未跨渠道发送。{writable && <Button size="small" onClick={() => { setAlternateValue(job.alternate_contact?.target || ""); setTransfer(true); }}>转用此渠道</Button>} <a href={job.alternate_contact.source} target="_blank" rel="noreferrer">打开来源页面</a>，可在客户资料中补充该联系方式后准备消息。</span>} />}{!!job.navigation_history?.length && <details><summary>查看执行步骤</summary><ol>{job.navigation_history.map((step, index) => <li key={index}>{step}</li>)}</ol></details>}</>}
        {job.finished_at && <p>更新时间：{new Date(job.finished_at).toLocaleString("zh-CN")}</p>}
        <p>动作：{prefill ? "预填邮件，手机手动发送" : MOBILE_ACTIONS[job.snapshot.channel || executionApp]?.find(a => a.value === job.snapshot.action)?.label || "发送消息"}</p>
        <p>客户：{job.snapshot.lead_name}</p>
        {mail && <><p>发件人：{thunderbird ? "Thunderbird 当前账号" : prefill ? "以手机 Gmail 写信页为准" : gmailApp ? "Gmail 当前登录账号" : job.verified_sender || job.snapshot.sender}</p><p>主题：{job.snapshot.subject}</p></>}
        <p>收件人：{job.snapshot.target}</p><p style={{ whiteSpace: "pre-wrap" }}>{job.snapshot.body}</p>
        {job.status === "queued" && <Alert type="info" showIcon
          message={previousGmail ? "请先在网页核对上一封旧版 Gmail 邮件，再处理下一封。" : mobileQueueMessage(queuedPhone, executionApp, job.snapshot.engine)} />}
        {!mail && job.reason_code && resultHelp[job.reason_code] && <Alert style={{ marginBottom: 12 }} type={job.status === "unknown" ? "warning" : "info"} showIcon message={resultHelp[job.reason_code]} />}
        {!mail && job.finished_at && <details style={{ margin: "12px 0" }}><summary>查看执行截图{!job.screenshot_url && "（未获取）"}</summary>{job.screenshot_url ? <><p>任务结束时的手机页面，点击可放大。</p><Image src={job.screenshot_url} alt="手机执行结果截图" width={240} style={{ maxWidth: "100%" }} /></> : <p>本次未获取截图：可能是旧版记录、系统禁止截屏或已离开目标应用。文字结果仍保留。</p>}</details>}
        {writable && !review && ["queued", "claimed", "sending"].includes(job.status) && <Button danger loading={busy.cancel} onClick={() => act("cancel", async () => { setJob(await api(`/api/mobile/tasks/${taskId}/cancel`, json({}))); onChanged(); })}>停止本次执行</Button>}
        {!mail && ["needs_action", "request_submitted"].includes(job.status) && <Alert type="info" showIcon message={labels[job.status]} description="在手机执行记录中打开目标应用、复制消息或记录客户回复；完成手动操作后在沟通页回填实际结果。请求提交不会计为私信已发送。" />}
        {!mail && job.status === "unavailable" && <Alert type="info" showIcon message="本次任务已完成" description="已确认此目标无法通过本次渠道联系，原因及截图已保留，无需继续处理。未计为发送成功，手机可继续下一条任务。" />}
        {!mail && ["failed", "cancelled"].includes(job.status) && <Alert type="info" message="本次没有确认发送成功，记录已保留。请核对手机聊天及上述原因；可返回任务切换为人工执行。" />}
        {writable && canTakeOver(job.status) && <Popconfirm title="已在手机核实这条消息没有发出？" description="将保留执行记录，切换后仍需人工核对并记录结果。" okText="确认未发出，转人工" cancelText="取消" onConfirm={() => act("manual",async()=>{
          await api(`/api/communication/tasks/${taskId}`,json({execution_mode:"manual"},"PATCH"));
          await onChanged(); setOpen(false);
        })}><Button style={{marginTop:12}} loading={busy.manual}>改为人工执行</Button></Popconfirm>}
        {writable && review && <>
          <Alert type="warning" showIcon message={thunderbird && job.reason_code === "thunderbird_compose_open"
            ? "请先在手机查看写信窗口的提示，核实结果前切勿再次点击发送。"
            : prefill || gmailApp || thunderbird
            ? "请检查实际发件账号的已发送、发件箱和草稿。仍在排队、撤销中或离线时，请保留待核对，切勿重发。"
            : platform === "gmail" ? "请核对本人 Gmail 已发送和发件箱。排队、撤销中或离线时请保留待核对，切勿重发。" : "请核实这条消息的实际聊天记录，再选择结果。"}
            description={<>
              {wait > 0
                ? `约 ${wait} 秒后可以保存本条结果${gmailWaiting ? "" : "，其他任务可继续"}。页面会自动更新。`
                : opened ? "这里只记录结果，不会发送邮件。" : "这里只记录核对结果，不会重新发送。无法确定时请保留待核对状态。"}
              {gmailWaiting && <div>核对前，这台手机的后续 Gmail 任务会等待，其他渠道可继续。处理完后请回手机助手继续工作。</div>}
            </>} />
          <Input.TextArea placeholder="填写核对情况（至少 4 个字）" maxLength={1000} value={reason}
            onChange={e => setReason(e.target.value)} style={{ marginTop: 12 }} />
          <Space wrap style={{ marginTop: 12 }}>{[true, false].map(sent => <Button key={String(sent)}
            disabled={wait > 0 || reason.trim().length < 4 || busy.true || busy.false} loading={busy[String(sent)]}
            onClick={() => act(String(sent), async () => {
              setJob(await api<Job>(`/api/mobile/tasks/${taskId}/resolve`, json({ sent, reason: reason.trim() })));
              setReason("");
              onResolved?.(gmailWaiting ? "已保存核对结果。请回手机助手点「继续工作」。" : prefill ? "已保存旧版邮件的核对结果。" : undefined);
              onChanged();
            })}>{sent ? "确认已发出" : "确认未发出"}</Button>)}</Space>
        </>}
      </> : mail && !fromDevice ? <Typography.Text type="secondary">请在邮件编辑区选择手机邮件和执行手机，预览并逐封确认。</Typography.Text> : fromDevice ? <Typography.Text type="secondary">{busy.load ? "正在读取执行记录…" : "记录不可用，请刷新手机列表。"}</Typography.Text> : <>
        <p>选择你绑定的手机，预览完整消息后确认。手机上仍会核对目标，防止用错会话。</p>
        <Select aria-label="手机联系动作" style={{ width: "100%", marginBottom: 12 }} value={contactAction} options={MOBILE_ACTIONS[platform] || []} onChange={v => { setContactAction(v); setPreview(undefined); }} />
        <Select placeholder="选择已就绪手机" style={{ width: "100%" }} value={device} onChange={v => { setDevice(v); setPreview(undefined); }} options={devices.filter(d => d.status !== "revoked").map(d => ({ value: d.id, disabled: !supports(d), label: `${d.label} · ${d.capabilities?.accounts?.[platform] || (platform !== "whatsapp" ? "App 当前登录账号" : d.account || "App 当前登录账号")} · ${!d.online ? "离线" : labels[d.status] || d.status}` }))} />
        {!devices.some(supports) && <Alert style={{ marginTop: 12 }} type="info" message="暂无可用手机。请检查设备连接、应用安装和登录状态。" />}
        <p><a href="/devices">管理手机与配对</a></p>
        <Button disabled={!device || !writable} loading={busy.preview} onClick={() => act("preview", async () => setPreview(await api(`/api/mobile/tasks/${taskId}/preview`, json({ device_id: device, preview_hash: "0".repeat(64), action: contactAction }))))}>预览消息</Button>
        {preview && <Card title="确认本次发送" style={{ marginTop: 16 }}><p>本方账号：{preview.payload.sender}</p><p>收件人：{preview.payload.target}</p><p style={{ whiteSpace: "pre-wrap" }}>{preview.payload.body}</p><Button type="primary" disabled={!writable} loading={busy.confirm} onClick={() => act("confirm", async () => { setJob(await api(`/api/mobile/tasks/${taskId}/confirm`, json({ device_id: device, preview_hash: preview.preview_hash, action: contactAction }))); setPreview(undefined); onChanged(); })}>确认交给手机执行</Button></Card>}
      </>}
    </Drawer></>;
}
