"use client";
import { afterCommit } from "@/lib/after-commit";
import { Alert, Button, Card, Collapse, Drawer, Form, Grid, Modal, Popover, Select, Space, Spin, Switch, Table, Tag, Input, message } from "antd";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { HeroBand } from "@/components/ui";
import { useOperator } from "@/lib/auth";
import { api, json } from "@/lib/api";
import { DIRECTORY_TYPES as TYPES, DIRECTORY_VIEWS, DIRECTORY_LIMIT, joinScope, salesListUrl, type DirectoryFilter, type JoinScope } from "@/lib/directory-join";
import JoinDrawer from "./JoinDrawer";
import css from "./pool.module.css";

const typeLabel = (id: number) => TYPES.find((t) => t.value === id)?.label || String(id);
const time = (v?: string | null) => v ? new Date(v).toLocaleString("zh-CN") : "未同步";
const statusLabels: Record<string, string> = { queued: "等待同步", running: "同步中", completed: "同步完成", failed: "同步失败" };
type Sync = { id: string; status: string; business_type_ids: number[]; created_at: string; finished_at: string | null; error: string | null; counts: Record<string, number> | null };
type Authority = { id: number; name: string; region: string | null; count: number | null };
type Region = Authority & { business_type_ids: number[]; auto_sync: boolean; interval_hours: number; next_sync_at: string | null; last_success_at: string | null; pool_count: number; counts: Record<string, number>; type_versions: Record<string, { synced_at: string; extract_date?: string | null }>; latest_sync: Sync | null };
type Entry = { fhrsid: number; name: string; address: string | null; postcode: string | null; business_type_id: number; present: boolean; discovery_kind: string; last_change_kind: string; first_seen_at: string; last_seen_at: string; last_changed_at: string; inspection_pending: boolean; lead_id?: string | null; assigned_to?: string | null; batch_keys?: string[] };
type Values = { authority_id: number; business_type_ids: number[]; auto_sync: boolean; interval_hours: number };

export default function DirectoryPage() {
  return <Suspense fallback={<Spin />}><DirectoryRoute /></Suspense>;
}

function DirectoryRoute() {
  const target = useSearchParams().get("batch") || undefined;
  return <DirectoryPool key={target} target={target} />;
}

function DirectoryPool({ target }: { target?: string }) {
  const { me } = useOperator();
  const compact = Grid.useBreakpoint().md === false;
  const canManage = me?.role === "admin";
  const canJoin = canManage || me?.role === "director";
  const [regions, setRegions] = useState<Region[]>([]);
  const [authorities, setAuthorities] = useState<Authority[]>([]);
  const [selected, setSelected] = useState<number>();
  const [targetRegion, setTargetRegion] = useState<string | null>();
  const [data, setData] = useState<{ key: string; items: Entry[]; total: number; error?: string }>();
  const [checked, setChecked] = useState<number[]>([]);
  const [join, setJoin] = useState<{ scope: JoinScope; count: number }>();
  const [page, setPage] = useState(1);
  const [view, setView] = useState<DirectoryFilter["view"]>("current");
  const [kind, setKind] = useState<number>();
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [showSources, setShowSources] = useState(false);
  const [busy, setBusy] = useState<string>();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<Region | null>(null);
  const [history, setHistory] = useState<Sync[] | null>(null);
  const [online, setOnline] = useState<boolean | null>(null);
  const [form] = Form.useForm<Values>();
  const [notices, holder] = message.useMessage();
  const error = useCallback((e: Error) => { notices.error(e.message); }, [notices]);
  const load = useCallback(async () => {
    const [rows, worker] = await Promise.all([api<Region[]>("/api/directory/regions"), api<{ online: boolean }>("/api/directory/status")]);
    setRegions(rows); setOnline(worker.online);
    setSelected((id) => id ?? rows[0]?.id);
  }, []);
  useEffect(() => afterCommit(() => { load().catch(error); const timer = setInterval(() => load().catch(() => {}), 5000); return () => clearInterval(timer); }), [load, error]);
  useEffect(() => afterCommit(() => {
    if (!target) return;
    const controller = new AbortController();
    api<{ batch_key: string; region: string | null }[]>("/api/batches", { signal: controller.signal })
      .then((batches) => setTargetRegion(batches.find((b) => b.batch_key === target)?.region ?? null))
      .catch((e: Error) => { if (!controller.signal.aborted) { setTargetRegion(null); error(e); } });
    return () => controller.abort();
  }), [target, error]);
  const region = target
    ? regions.find((r) => r.name === targetRegion)
    : selected === undefined ? regions[0] : regions.find((r) => r.id === selected);
  const latest = region?.latest_sync;
  const resetScope = () => { setChecked([]); setPage(1); };
  const changeRegion = (id: number) => {
    setSelected(id); setView("current"); setKind(undefined); setQ(""); setSearch(""); setShowSources(false); resetScope();
  };
  useEffect(() => {
    if (q === search.trim()) return;
    const timer = setTimeout(() => { setQ(search.trim()); resetScope(); }, 300);
    return () => clearTimeout(timer);
  }, [q, search]);
  const params = new URLSearchParams({ authority_id: String(region?.id), view, page: String(page), q });
  if (kind) params.set("business_type_id", String(kind));
  const url = region ? `/api/directory/entries?${params}` : "";
  const key = `${url}:${latest?.id}:${latest?.status}:${refresh}`;
  useEffect(() => afterCommit(() => {
    if (!url) return;
    const controller = new AbortController();
    api<{ items: Entry[]; total: number }>(url, { signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted) setData({ ...result, key }); })
      .catch((e: Error) => {
        if (!controller.signal.aborted) setData({ items: [], total: 0, key, error: e.message });
      });
    return () => controller.abort();
  }), [url, key]);
  const rows = data?.key === key ? data : undefined;
  const loading = !rows || q !== search.trim();
  const count = checked.length || rows?.total || 0;
  const tooMany = count > DIRECTORY_LIMIT;
  const refreshAuthorities = async () => {
    setBusy("authorities");
    try { await api("/api/directory/authorities/refresh", { method: "POST" }); setAuthorities(await api<Authority[]>("/api/directory/authorities")); notices.success("地区名录已更新"); }
    catch (e) { error(e as Error); } finally { setBusy(undefined); }
  };
  const openForm = async (value: Region | null) => {
    setEditing(value); setOpen(true);
    if (!value) setAuthorities(await api<Authority[]>("/api/directory/authorities"));
  };
  useEffect(() => {
    if (!open) return;
    form.resetFields();
    if (editing) form.setFieldsValue({ authority_id: editing.id, business_type_ids: editing.business_type_ids, auto_sync: editing.auto_sync, interval_hours: editing.interval_hours });
  }, [open, editing, form]);
  const save = async (values: Values) => {
    setBusy("save");
    try {
      if (editing) await api(`/api/directory/regions/${editing.id}`, json(values, "PATCH"));
      else { await api("/api/directory/regions", json(values)); changeRegion(values.authority_id); }
      setOpen(false); await load(); notices.success(editing ? "同步设置已保存，调整类型后可点击立即同步" : "地区已加入门店池，首次同步已排队");
    } catch (e) { error(e as Error); } finally { setBusy(undefined); }
  };
  const sync = async () => {
    if (!region) return;
    setBusy("sync");
    try { await api(`/api/directory/regions/${region.id}/sync`, { method: "POST" }); await load(); notices.success("同步已排队，离开页面后也会继续"); }
    catch (e) { error(e as Error); } finally { setBusy(undefined); }
  };
  const showHistory = async () => {
    if (!region) return;
    try { setHistory(await api<Sync[]>(`/api/directory/regions/${region.id}/syncs`)); } catch (e) { error(e as Error); }
  };
  return <>
    {holder}
    <HeroBand kicker="DIRECTORY" title="门店池"
      subtitle={canJoin ? "按地区和商户类型筛选门店，加入销售名单。" : "查看各地区的门店资料与来源更新。"}
      extra={<div className={css.heroActions}>
        <Select aria-label="选择关注地区" className={css.region} disabled={!!target} placeholder="选择关注地区"
          showSearch optionFilterProp="label" value={region?.id} onChange={changeRegion}
          options={regions.map((r) => ({ value: r.id, label: `${r.name} · ${r.pool_count} 家` }))} />
        {canManage && !target && <Button type={region ? "default" : "primary"} onClick={() => openForm(null).catch(error)}>添加地区</Button>}
        {region && <Button aria-expanded={showSources} onClick={() => setShowSources(!showSources)}>
          {showSources ? "收起来源管理" : "来源管理"}
        </Button>}
      </div>}
    />
    <div className={css.pool}>
      {target && <Alert type={targetRegion !== undefined && online !== null && !region ? "warning" : "info"} showIcon
        message={targetRegion === undefined || online === null ? "正在查找目标名单…" : region ? `追加到「${target}」 · 仅显示同地区门店` : "找不到目标名单对应的地区，请返回销售线索核对。"}
        action={<Space wrap><Link href={salesListUrl(target)}>返回名单</Link><Link href="/directory">取消指定名单</Link></Space>} />}
      {online === false && <Alert type="warning" showIcon message="同步服务暂不可用，排队任务会保留" description="已成功同步的门店池仍可浏览和建立名单，服务恢复后接续同步。" />}
      {showSources && region && <Card size="small" title="来源管理">
        <div className={css.head}>
          <div>FSA 来源 · {region.auto_sync ? `每 ${region.interval_hours} 小时同步 · 下次 ${time(region.next_sync_at)}` : <span>定期同步已关闭</span>}</div>
          <div className={css.actions}>
            <Button onClick={showHistory}>同步记录</Button>
            {canManage && <>
              <Button disabled={!!busy || ["queued", "running"].includes(latest?.status || "")} loading={busy === "sync"} onClick={sync}>立即同步</Button>
              <Button onClick={() => openForm(region).catch(error)}>同步设置</Button>
            </>}
          </div>
        </div>
        <p className={css.muted}>定期同步范围 · {region.business_type_ids.map(typeLabel).join(" / ")}</p>
        {TYPES.filter((t) => region.type_versions[t.value] || region.business_type_ids.includes(t.value)).map((t) =>
          <p key={t.value}>{t.label} · {region.counts[t.value] || 0} 家 · 上次成功 {time(region.type_versions[t.value]?.synced_at)}</p>)}
        {latest?.counts && <div>本轮基线 {latest.counts.baseline} · 新增 {latest.counts.added} · 变更 {latest.counts.changed} · 未发现 {latest.counts.missing} · 重新发现 {latest.counts.reappeared}</div>}
        <div className={css.muted}>首次发现不代表新开业，未发现不直接视为关闭。同步保留已有名单、人工官网和跟进记录。</div>
      </Card>}
      {latest?.error && <Alert type="warning" showIcon message="本次同步失败，继续使用最后成功的数据" description={latest.error} />}
      {region?.business_type_ids.some((id) => !region.type_versions[String(id)]) &&
        <Alert type="info" message="所选类型尚未全部同步，成功同步后才能从这些类型建立名单" />}
      {!region && !target && (online === null ? <Spin /> :
        <Alert type="info" showIcon message={canManage ? "添加关注地区，先同步门店池" : "请管理员添加地区并同步门店池"}
          description="首次同步作为基线，后续出现的门店标记为新增发现。" />)}
      {region && <Card size="small" title={<div className={css.cardTitle}>
        <span>来源门店</span>
        <div className={css.sync}>
          <Tag color={latest?.status === "failed" ? "orange" : latest?.status === "completed" ? "green" : "blue"}>
            {statusLabels[latest?.status || ""] || "尚未同步"}
          </Tag>
          {region.last_success_at && <span className={css.muted}>上次成功 {time(region.last_success_at)}</span>}
        </div>
      </div>}>
        <div className={css.head}>
          <div className={css.filters}>
            <Input.Search className={css.search} placeholder="搜索门店名称" maxLength={256} allowClear value={search}
              onChange={(e) => setSearch(e.target.value)}
              onSearch={(value) => { if (q !== value.trim()) { setQ(value.trim()); resetScope(); } }} />
            <Select aria-label="发现状态" className={css.discovery} value={view} onChange={(value) => { setView(value); resetScope(); }} options={[...DIRECTORY_VIEWS]} />
            <Select aria-label="商户类型" allowClear className={css.type} placeholder="商户类型" value={kind} onChange={(value) => { setKind(value); resetScope(); }}
              options={TYPES.map((item) => ({ value: item.value, label: `${item.label} · ${region.counts[item.value] || 0} 家在册` }))} />
          </div>
          {canJoin && <Button type="primary" disabled={!count || loading || !!rows?.error || tooMany || view === "missing"}
            onClick={() => setJoin({ scope: joinScope({ authority_id: region.id, view, q, business_type_id: kind }, checked), count })}>
            加入销售名单{!loading && count ? ` · ${count} 家` : ""}
          </Button>}
        </div>
        <div className={css.summary} aria-live="polite">
          {loading ? "正在读取门店…" : rows?.error ? null : <>
            <span>当前筛选 <b>{rows?.total || 0}</b> 家</span>
            {!!checked.length && <>
              <strong>已勾选 {checked.length} 家</strong>
              <Button type="link" size="small" onClick={() => setChecked([])}>清空勾选</Button>
            </>}
            {canJoin && <span className={css.muted}>
              {view === "missing" ? "本次未发现的门店暂不能加入名单" :
                tooMany ? "一次最多加入 5,000 家，请缩小范围或勾选部分门店" :
                checked.length ? "跨页保留，切换地区或筛选时清空勾选" :
                "未勾选时预览全部筛选结果，确认后才加入"}
            </span>}
          </>}
        </div>
        {rows?.error ? <Alert type="error" message={rows.error} action={<Button onClick={() => setRefresh((v) => v + 1)}>重新读取</Button>} /> :
          <Table<Entry> rowKey="fhrsid" size="small" dataSource={rows?.items ?? []} loading={loading}
            scroll={compact ? undefined : { x: 870 }} tableLayout={compact ? "fixed" : undefined}
            rowSelection={canJoin ? {
              selectedRowKeys: checked, preserveSelectedRowKeys: true,
              onChange: (ids) => setChecked(ids.map(Number)),
              getCheckboxProps: (row) => ({ disabled: !row.present || loading, "aria-label": `选择 ${row.name}` }),
            } : undefined}
            pagination={{ current: page, pageSize: 100, total: rows?.total || 0, showSizeChanger: false, onChange: setPage, showTotal: (n) => `共 ${n} 家` }}
            columns={compact ? [{
              title: "门店与名单",
              render: (_, row) => <div className={css.compactEntry}>
                <EntryName row={row} />
                <EntryAddress row={row} />
                <div>名单　<Membership row={row} target={target} /></div>
                <div>负责人　{row.assigned_to || "未分配"}</div>
                <Discovery row={row} />
              </div>,
            }] : [
              { title: "门店", dataIndex: "name", width: "25%", render: (_, row) => <EntryName row={row} /> },
              { title: "类型与地址", width: "26%", render: (_, row) => <EntryAddress row={row} /> },
              { title: "销售名单", render: (_, row) => <Membership row={row} target={target} /> },
              { title: "负责人", width: "13%", render: (_, row) => row.assigned_to || <span className={css.muted}>未分配</span> },
              { title: "发现状态", width: 178, render: (_, row) => <Discovery row={row} /> },
            ]} />}
      </Card>}
    </div>
    {join && region && me && canJoin && <JoinDrawer region={region.name} userId={me.id} target={target} {...join}
      onClose={() => { setJoin(undefined); setRefresh((v) => v + 1); }} />}
    <Modal title={editing ? `同步设置 · ${editing.name}` : "添加关注地区"} open={open} onCancel={() => !busy && setOpen(false)} footer={null} destroyOnHidden>
      <Form name="directory-config" form={form} layout="vertical" initialValues={{ business_type_ids: [1, 7843, 7844], auto_sync: true, interval_hours: 24 }} onFinish={save}>
        {!editing && <>
          <Form.Item name="authority_id" label="地区" rules={[{ required: true }]}><Select showSearch optionFilterProp="label" options={authorities.filter((a) => !regions.some((r) => r.id === a.id)).map((a) => ({ value: a.id, label: `${a.name} · 全部食品经营场所 ${a.count ?? "未知"} 家` }))} /></Form.Item>
          <Button loading={busy === "authorities"} onClick={refreshAuthorities} style={{ marginBottom: 16 }}>更新地区名录</Button>
        </>}
        <Form.Item name="business_type_ids" label="同步类型" rules={[{ required: true, type: "array", min: 1 }]}><Select mode="multiple" options={TYPES} /></Form.Item>
        <Form.Item name="auto_sync" label="定期同步" valuePropName="checked"><Switch /></Form.Item>
        <Form.Item name="interval_hours" label="同步频率"><Select options={[{ value: 24, label: "每天" }, { value: 72, label: "每三天" }, { value: 168, label: "每周" }]} /></Form.Item>
        <Button type="primary" htmlType="submit" block loading={busy === "save"}>{editing ? "保存设置" : "添加并首次同步"}</Button>
      </Form>
    </Modal>
    <Drawer title={`${region?.name ?? ""} · 同步记录`} open={history !== null} onClose={() => setHistory(null)} width={600}>
      {(history || []).map((run) => <Card key={run.id} size="small" title={`${time(run.created_at)} · ${statusLabels[run.status]}`} style={{ marginBottom: 12 }}>
        <p>{run.business_type_ids.map(typeLabel).join(" / ")}</p>
        {run.counts && <p>总数 {run.counts.total} · 基线 {run.counts.baseline} · 新增 {run.counts.added} · 变更 {run.counts.changed} · 未发现 {run.counts.missing} · 重新发现 {run.counts.reappeared}</p>}
        {run.error && <Alert type="warning" message={run.error} />}
        {run.status === "completed" && <Changes syncId={run.id} />}
      </Card>)}
    </Drawer>
  </>;
}

function EntryName({ row }: { row: Entry }) {
  return <div>
    <div className={css.shop}>{row.lead_id ? <Link href={`/leads/${row.lead_id}`}>{row.name}</Link> : row.name}</div>
    <div className={css.muted}>FSA {row.fhrsid} {row.inspection_pending && <Tag color="gold">待首次检查</Tag>}</div>
  </div>;
}

function EntryAddress({ row }: { row: Entry }) {
  return <div>
    <div>{typeLabel(row.business_type_id)}</div>
    <div className={css.muted}>{[row.address, row.postcode].filter(Boolean).join(" · ")}</div>
  </div>;
}

function Discovery({ row }: { row: Entry }) {
  return <div>
    {!row.present ? <Tag color="orange">本次未发现</Tag> : row.discovery_kind === "added" ? <Tag color="green">后续新增</Tag> : <Tag>初始基线</Tag>}
    <div className={css.muted}>首次 {time(row.first_seen_at)}</div>
    <div className={css.muted}>最近 {time(row.last_seen_at)}</div>
  </div>;
}

function Membership({ row, target }: { row: Entry; target?: string }) {
  const keys = row.batch_keys ?? [];
  const first = target && keys.includes(target) ? target : keys[0];
  if (!first) return <span className={css.muted}>{row.lead_id ? "可复用门店" : "未加入"}</span>;
  return <>
    <Link className={css.batch} href={salesListUrl(first)}>{first}</Link>
    {first === target && <div><Tag color="green">已在目标名单</Tag></div>}
    {keys.length > 1 && <Popover placement="bottomLeft" trigger="click" title="所在名单" content={
      <div className={css.links}>{keys.map((key) => <Link key={key} href={salesListUrl(key)}>{key}</Link>)}</div>
    }><Button size="small" type="link">共 {keys.length} 份名单</Button></Popover>}
  </>;
}

function Changes({ syncId }: { syncId: string }) {
  const [rows, setRows] = useState<{ fhrsid: number; name: string; kind: string; diff: Record<string, { before: unknown; after: unknown }> }[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [opened, setOpened] = useState(false);
  useEffect(() => {
    if (!opened) return;
    api<{ total: number; items: typeof rows }>(`/api/directory/syncs/${syncId}/changes?page=${page}`).then((r) => { setRows(r.items); setTotal(r.total); }).catch((e: Error) => message.error(e.message));
  }, [syncId, opened, page]);
  return <Collapse ghost onChange={(keys) => setOpened(!!keys.length)} items={[{ key: "changes", label: "查看新增与变更", children: <Table rowKey="fhrsid" size="small" dataSource={rows} pagination={{ current: page, total, pageSize: 100, showSizeChanger: false, onChange: setPage }} columns={[
    { title: "门店", dataIndex: "name" }, { title: "变化", dataIndex: "kind", render: (kind: string) => ({ baseline: "基线", added: "新增", changed: "变更", missing: "本次未发现", reappeared: "重新发现" }[kind] || kind) },
    { title: "明细", dataIndex: "diff", render: (diff: Record<string, { before: unknown; after: unknown }>) => Object.entries(diff).map(([key, value]) => `${({ name: "名称", address: "地址", postcode: "邮编", lat: "纬度", lng: "经度", raw: "登记信息", authority_id: "地区" }[key] || key)}：${typeof value.before === "object" ? "登记信息" : String(value.before ?? "未记录")} → ${typeof value.after === "object" ? "登记信息更新" : String(value.after ?? "未记录")}`).join("；") },
  ]} /> }]} />;
}
