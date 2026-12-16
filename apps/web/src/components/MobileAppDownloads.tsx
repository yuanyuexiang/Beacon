"use client";
import { Alert, Button, Card, Checkbox, Collapse, Empty, Input, Modal, Progress, QRCode, Space, Tag, Typography } from "antd";
import { useCallback, useEffect, useState } from "react";
import { api, json } from "@/lib/api";
import { useOperator } from "@/lib/auth";
import { pairingAddress, pairingServer } from "@/lib/mobile-channels";
import { uploadMobileApp } from "@/lib/mobile-app-upload";
import { afterCommit } from "@/lib/after-commit";

type Release = {id:string;version_name:string;version_code:number;size:number;sha256:string;signer_sha256:string;uploaded_at:string;published_at?:string;notes?:string;development_signature?:boolean;requires_signer_migration?:boolean};
type Catalog = {current:Release|null;previous:Release|null;drafts:Release[];server?:string;max_bytes:number;validator_available?:boolean;legacy_reinstall_required?:boolean};
type Download = {path:string;expires_at:string};
const version = (r:Release) => `${r.version_name} · 构建 ${r.version_code}`;
const reinstall = "旧开发签名版无法覆盖安装，卸载会清除本地数据。请先核对未结算任务并同步回复，确认无待处理数据后再卸载旧版。安装新版后重新配对，按需开启无障碍和通知权限。";

export default function MobileAppDownloads() {
  const {me}=useOperator();
  const [data,setData]=useState<Catalog>();
  const [error,setError]=useState<string>(), [notice,setNotice]=useState<string>();
  const [busy,setBusy]=useState<string>(), [file,setFile]=useState<File>(), [notes,setNotes]=useState("");
  const [link,setLink]=useState<Download>(), [address,setAddress]=useState(""), [now,setNow]=useState(() => Date.now());
  const [uploadPercent,setUploadPercent]=useState(0);
  const [pending,setPending]=useState<{item:Release;current:Release|null;rollback:boolean}>();
  const [acknowledged,setAcknowledged]=useState(false);
  const migrating=!!pending?.item.requires_signer_migration;
  const refresh=useCallback(async () => {
    const response=await api<Catalog>("/api/mobile/app");setData(response);
    if(response.legacy_reinstall_required) setLink(old => old?.path.startsWith(`/api/mobile/app-download/${response.current?.id}?`) ? old : undefined);
    setAddress(old => old || pairingAddress("",localStorage.getItem("beacon-mobile-server"),window.location.origin,response.server));
  },[]);
  useEffect(() => afterCommit(() => {void refresh().catch(e => setError(e.message));}),[refresh]);
  useEffect(() => {if(!link) return; const timer=setInterval(() => setNow(Date.now()),1000);return () => clearInterval(timer);},[link]);
  const run=async (operation:string,fn:()=>Promise<void>) => {
    setBusy(operation);setError(undefined);setNotice(undefined);
    try {await fn();} catch(e) {setError((e as Error).message);} finally {setBusy(undefined);}
  };
  const makeLink=async (downloadNow:boolean) => {
    const value=await api<Download>("/api/mobile/app/download-link",json({}));
    setNow(Date.now());setLink(value);
    if(downloadNow) window.location.assign(value.path);
  };
  const publish=(item:Release,rollback=false) => {
    setError(undefined);
    setAcknowledged(false);
    setPending({item,current:data?.current ?? null,rollback});
  };
  const confirmPublish=async () => {
    if(!pending || busy || (migrating && !acknowledged)) return;
    const {item,current,rollback}=pending;
    await api(`/api/mobile/app/${item.id}/publish`,json({
      expected_current_id:current?.id ?? null,notes,rollback,
      ...(migrating ? {confirm_signer_migration:item.signer_sha256} : {}),
    }));
    setPending(undefined);
    setNotes("");
    setLink(undefined);
    setNotice(migrating ? "已切换正式签名并发布，旧签名下载链接已失效" : rollback ? "已回退下载版本" : "安装包已发布");
    await refresh();
  };
  let qr="";
  const expired=!!link && now>=new Date(link.expires_at).getTime();
  if(link && !expired) {try {const base=pairingServer(address);if(!["127.0.0.1","localhost"].includes(new URL(base).hostname)) qr=new URL(link.path,base).href;} catch { /* Local development needs a phone-reachable LAN address. */ }}
  return <Card title="下载手机 App" style={{marginBottom:20}} extra={<Button disabled={!!busy} onClick={() => void run("refresh",refresh)}>刷新版本</Button>}>
    <Modal open={!!pending} title={migrating ? "切换正式签名并发布？" : pending?.rollback ? "回退到上一版本？" : "发布这个安装包？"}
      okText={migrating ? "确认换签并发布" : pending?.rollback ? "确认回退" : "发布此版本"} cancelText="取消"
      confirmLoading={busy==="publish"} okButtonProps={{danger:migrating,disabled:migrating && !acknowledged}}
      onCancel={() => {if(!busy) {setPending(undefined);setError(undefined);}}}
      onOk={() => void run("publish",confirmPublish)}>
      {pending && <>
        {error && <Alert type="error" showIcon message={error} />}
        <p>{version(pending.item)} · {(pending.item.size/1024**2).toFixed(1)} MB</p>
        {migrating ? <>
          <Alert type="warning" showIcon message="换签后旧链接失效，不能回退到旧签名版本" description={reinstall} />
          <p>当前证书 SHA-256（开发）<br/><Typography.Text code style={{overflowWrap:"anywhere"}}>{pending.current?.signer_sha256}</Typography.Text></p>
          <p>目标证书 SHA-256（正式）<br/><Typography.Text code style={{overflowWrap:"anywhere"}}>{pending.item.signer_sha256}</Typography.Text></p>
        </> : <>
          {pending.item.development_signature && <p>此包使用开发签名。正式交付应使用固定的专用发布签名。</p>}
          <p>{pending.rollback ? "回退会更换下载版本，不会自动更改手机已安装的 App。" : "发布后，用户会下载这个版本。请确认已完成测试，并妥善保管原签名密钥。"}</p>
          {pending.current?.version_code===pending.item.version_code && !pending.rollback && <p>版本号与当前一致，后续正式更新建议递增构建版本号。</p>}
        </>}
        <p style={{whiteSpace:"pre-wrap",maxHeight:200,overflow:"auto"}}>{notes || "未填写更新说明"}</p>
        {migrating && <Checkbox checked={acknowledged} onChange={e => setAcknowledged(e.target.checked)}>我已核对证书，确认旧签名手机需要重装并重新配对</Checkbox>}
      </>}
    </Modal>
    {error && !pending && <Alert type="error" showIcon message={error} style={{marginBottom:12}} />}
    {notice && <Alert type="success" showIcon message={notice} style={{marginBottom:12}} />}
    {data?.current ? <div style={{display:"flex",flexDirection:"column",alignItems:"flex-start",gap:16}}>
      <Space wrap size={[12,8]}><Typography.Text strong>Beacon Android 手机助手</Typography.Text><Tag>{version(data.current)}</Tag><Typography.Text type="secondary">{(data.current.size/1024**2).toFixed(1)} MB · 更新于 {new Date(data.current.published_at || data.current.uploaded_at).toLocaleString("zh-CN")}</Typography.Text></Space>
      {data.current.notes && <Typography.Paragraph style={{whiteSpace:"pre-wrap",margin:0}}>{data.current.notes}</Typography.Paragraph>}
      {data.legacy_reinstall_required && <Alert type="warning" showIcon message="仅旧开发签名版用户需要重装，已安装正式版的用户可正常更新" description={reinstall} />}
      <Space wrap size={[12,12]}><Button type="primary" loading={busy==="download"} disabled={!!busy} onClick={() => void run("download",() => makeLink(true))}>下载 Android App</Button><Button loading={busy==="qr"} disabled={!!busy} onClick={() => void run("qr",() => makeLink(false))}>手机扫码下载</Button></Space>
      <Typography.Paragraph type="secondary" style={{margin:0,lineHeight:1.8,maxWidth:960}}>先下载安装 App，再扫描下方配对二维码绑定。Android 提示安装权限时，仅为本次下载使用的浏览器允许安装；当前不提供 iPhone 安装包。</Typography.Paragraph>
    </div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={data ? "管理员尚未发布安装包，请联系管理员上传发布" : "正在读取 App 版本…"} />}
    {link && <Card size="small" title="扫码下载安装包 · 不是设备配对码" style={{marginTop:16}}>
      {expired ? <Alert type="info" message="下载二维码已过期，请重新点击“手机扫码下载”" /> : <Space align="start" wrap size="large">
        {qr ? <QRCode value={qr} size={180} /> : <Typography.Paragraph>请填写手机能访问的平台地址，生成下载二维码。</Typography.Paragraph>}
        <div style={{maxWidth:"100%",width:400}}><Typography.Paragraph>用手机浏览器或相机扫码下载，无需先登录或配对。链接在 {new Date(link.expires_at).toLocaleTimeString("zh-CN")} 前有效。</Typography.Paragraph><label>手机下载访问地址<Input aria-label="手机下载访问地址" value={address} onChange={e => setAddress(e.target.value)} placeholder="https://你的平台域名" /></label><Typography.Paragraph type="secondary">云端使用平台 HTTPS 地址，本地填写电脑的局域网地址，不能填 localhost。</Typography.Paragraph><a href={link.path} download>在本机下载同一安装包</a></div>
      </Space>}
    </Card>}
    {me?.role==="admin" && <Collapse style={{marginTop:16}} items={[{key:"manage",label:"安装包管理 · 仅管理员",children:<>
      {data?.validator_available===false && <Alert type="warning" showIcon message="服务器暂未配置 APK 校验工具，请联系技术方；已有版本仍可下载。" style={{marginBottom:12}} />}
      <p>上传完整 Release APK。校验通过后为待发布状态，不会立即替换用户下载版本。更新须使用相同签名，旧开发签名切换到指定正式证书需单独确认。</p>
      <Space wrap><input aria-label="选择 Android APK" type="file" accept=".apk,application/vnd.android.package-archive" disabled={!!busy} onChange={e => setFile(e.target.files?.[0])} /><Button loading={busy==="upload"} disabled={!!busy || !file || data?.validator_available===false} onClick={() => void run("upload",async () => {
        if(!file) return;
        if(!file.name.toLowerCase().endsWith(".apk")) throw new Error("请选择 .apk 安装包");
        if(file.size>(data?.max_bytes || 256*1024**2)) throw new Error("安装包不能超过 256 MB");
        setUploadPercent(0);
        const result=await uploadMobileApp(file,setUploadPercent);
        await refresh();setNotice(result.already_published ? "此安装包已发布，无需重复发布" : "上传校验通过，请在待发布区域核对版本和签名");
      })}>上传并校验</Button></Space>
      {busy==="upload" && <div role="status"><Progress percent={uploadPercent} status="active" /><Typography.Text type="secondary">{uploadPercent===100 ? "文件已传完，正在校验签名与版本…" : "正在分段上传安装包，请保持页面打开…"}</Typography.Text></div>}
      <Input.TextArea aria-label="App 更新说明" value={notes} onChange={e => setNotes(e.target.value)} maxLength={3000} rows={3} placeholder="填写这个版本的更新说明，发布后用户可见" style={{marginTop:16,marginBottom:12}} />
      {data?.drafts?.map(item => <Card key={item.id} size="small" title={<Space wrap><Tag>待发布</Tag>{version(item)}</Space>} style={{marginBottom:12}} extra={<Button type="primary" disabled={!!busy} onClick={() => publish(item)}>{item.requires_signer_migration ? "核对并切换签名" : "发布此版本"}</Button>}>
        {item.requires_signer_migration && <Alert type="warning" showIcon message="首次切换到正式签名，旧版用户需要重装并重新配对。确认前仍提供原版下载。" />}
        <p>大小：{(item.size/1024**2).toFixed(1)} MB · 上传于 {new Date(item.uploaded_at).toLocaleString("zh-CN")}</p><Typography.Text type="secondary" style={{overflowWrap:"anywhere"}}>文件 SHA-256：{item.sha256}<br />签名 SHA-256：{item.signer_sha256}</Typography.Text>
      </Card>)}
      {data?.previous && <Space wrap><Typography.Text>上一版本：{version(data.previous)}</Typography.Text><Button disabled={!!busy} onClick={() => publish(data.previous!,true)}>回退到上一版本</Button></Space>}
    </>}]} />}
  </Card>;
}
