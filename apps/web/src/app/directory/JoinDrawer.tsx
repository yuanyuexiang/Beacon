"use client";

import { Alert, Button, Checkbox, Drawer, Form, Input, Radio, Select, Space, Spin, message } from "antd";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { afterCommit } from "@/lib/after-commit";
import { api, ApiError, json } from "@/lib/api";
import {
  batchNameError, DIRECTORY_TYPES, DIRECTORY_VIEWS, salesListUrl, suggestedBatchName,
  type DirectoryBatch, type JoinPreview, type JoinScope, type JoinTarget,
} from "@/lib/directory-join";
import css from "./pool.module.css";

type Member = { username: string; display_name: string | null };
type Props = {
  region: string;
  userId: string;
  scope: JoinScope;
  count: number;
  target?: string;
  onClose: () => void;
};

export default function JoinDrawer({ region, userId, scope, count, target, onClose }: Props) {
  const router = useRouter();
  const [notices, holder] = message.useMessage();
  const [mode, setMode] = useState<JoinTarget["mode"]>(target ? "append" : "create");
  const [name, setName] = useState("");
  const [batch, setBatch] = useState(target);
  const [owner, setOwner] = useState<string>();
  const [lookup, setLookup] = useState(true);
  const [batches, setBatches] = useState<DirectoryBatch[]>();
  const [members, setMembers] = useState<Member[]>();
  const [choicesError, setChoicesError] = useState<string>();
  const [attempt, setAttempt] = useState(0);
  const [pending, setPending] = useState(false);
  const submitting = useRef(false);
  const [result, setResult] = useState<{ key: string; preview?: JoinPreview; error?: string }>();
  const [retry, setRetry] = useState(0);

  useEffect(() => afterCommit(() => {
    const controller = new AbortController();
    const { signal } = controller;
    Promise.all([
      api<DirectoryBatch[]>(`/api/directory/regions/${scope.authority_id}/batches`, { signal }),
      api<Member[]>("/api/assignment/members", { signal }),
    ]).then(([lists, users]) => {
      if (signal.aborted) return;
      setBatches(lists);
      setMembers(users);
      setName(suggestedBatchName(region, scope.business_type_id, new Date(), lists));
    }).catch((e: Error) => { if (!signal.aborted) setChoicesError(e.message); });
    return () => controller.abort();
  }), [region, scope, attempt]);

  const key = mode === "create" ? name.trim() : batch ?? "";
  const validation = mode === "create" ? batchNameError(key) : !batch ? "请选择目标名单" :
    !batches?.some((b) => b.batch_key === batch) ? "名单不可用，请重新选择同地区名单" : undefined;
  const config: JoinTarget = { mode, batch_key: key, lookup, assigned_to: owner ?? null };
  const request = !validation && batches ? JSON.stringify({ ...scope, ...config }) : "";
  const current = result?.key === request ? result : undefined;
  const preview = current?.preview;
  const changed = preview && count !== preview.total;
  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const { signal } = controller;
    const timer = setTimeout(async () => {
      try {
        const data = await api<JoinPreview>("/api/directory/join/preview", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: request, signal,
        });
        if (!signal.aborted) setResult({ key: request, preview: data });
      } catch (e) {
        if (!signal.aborted) setResult({ key: request, error: (e as Error).message });
      }
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [request, retry]);

  const join = async () => {
    if (!preview?.selected || changed || submitting.current) return;
    submitting.current = true;
    setPending(true);
    try {
      const done = await api<JoinPreview & { batch_key: string; workflow_id: string | null }>(
        "/api/directory/join", json({ ...scope, ...config, token: preview.token }),
      );
      notices.success(`已加入 ${done.selected} 家${done.workflow_id ? "，可在名单中查看查找进度" : ""}`);
      router.push(salesListUrl(done.batch_key));
    } catch (e) {
      const conflict = e instanceof ApiError && e.status === 409;
      setResult({ key: request, error: (e as Error).message + (conflict ? "。请重新预览并核对范围。" : "") });
      setPending(false);
      submitting.current = false;
    }
  };

  const showExisting = () => {
    if (!preview?.existing_lead_ids.length) return;
    try {
      const subset = crypto.randomUUID();
      sessionStorage.setItem(`beacon-pool:${userId}:${subset}`, JSON.stringify({ batch: key, ids: preview.existing_lead_ids }));
      router.push(salesListUrl(key, subset));
    } catch {
      notices.error("浏览器无法保存当前门店范围。可打开整份名单再筛选。");
    }
  };

  const type = DIRECTORY_TYPES.find((t) => t.value === scope.business_type_id)?.label;
  const view = DIRECTORY_VIEWS.find((v) => v.value === scope.view)?.label;
  const scopeLabel = scope.scope === "selected" ? "已勾选" : "当前筛选全部";
  const owners = Object.entries(preview?.owner_counts ?? {}).map(([username, n]) => `${username} ${n} 家`);
  return <Drawer title="加入销售名单" open width={560} onClose={onClose}
    closable={!pending} keyboard={!pending} maskClosable={!pending}
    footer={<div className={css.actions}>
      <Button onClick={onClose} disabled={pending}>取消</Button>
      <Button type="primary" disabled={!preview?.selected || changed} loading={pending} onClick={join}>
        {preview?.selected ? `确认加入 ${preview.selected} 家` : "确认加入"}
      </Button>
    </div>}>
    {holder}
    <div className={css.scope}>
      <strong>{region} · {scopeLabel} {count} 家</strong>
      <div className={css.muted}>{[view, type || "全部类型", scope.q && `“${scope.q}”`, count > 100 && "包含其他分页"].filter(Boolean).join(" · ")}</div>
    </div>
    {choicesError ? <Alert showIcon type="error" message={choicesError} action={<Button size="small" onClick={() => {
      setChoicesError(undefined);
      setAttempt((x) => x + 1);
    }}>重试</Button>} /> : !batches ? <Spin /> : <>
      <Form layout="vertical" disabled={pending} component="div">
        <Form.Item label="加入方式">
          <Radio.Group value={mode} onChange={(e) => setMode(e.target.value)} options={[
            { value: "create", label: "新建名单" },
            { value: "append", label: "追加到已有名单", disabled: !batches.length && !target },
          ]} />
        </Form.Item>
        <Form.Item label={mode === "create" ? "名单名称" : "同地区名单"} validateStatus={validation ? "error" : undefined} help={validation}>
          {mode === "create"
            ? <Input aria-label="名单名称" value={name} maxLength={64} showCount onChange={(e) => setName(e.target.value)} />
            : <Select aria-label="同地区名单" showSearch optionFilterProp="label" placeholder="选择目标名单" value={batch} onChange={setBatch}
              options={batches.map((b) => ({ value: b.batch_key, label: `${b.batch_key} · ${b.candidate_count ?? "未知"} 家` }))} />}
        </Form.Item>
        <Form.Item label="给本次加入且未分配的门店指定负责人">
          <Select aria-label="指定负责人" placeholder="暂不分配" allowClear showSearch optionFilterProp="label" value={owner} onChange={setOwner}
            options={members?.map((u) => ({ value: u.username, label: u.display_name ? `${u.display_name}（${u.username}）` : u.username }))} />
        </Form.Item>
        <Form.Item>
          <Checkbox checked={lookup} onChange={(e) => setLookup(e.target.checked)}>同时查找联系方式</Checkbox>
          <div className={css.muted}>{lookup
            ? "仅处理新加入的门店，优先复用已有资料。自动记录 Overture 和 Google Places 提供的联系方式，再按策略预筛并查找官网联系方式。Google 和 AI 查询可能产生费用。"
            : "只加入门店，保留已有资料，不发起查询。之后可在名单中同步来源资料或查找官网联系方式。"}</div>
        </Form.Item>
      </Form>
      <section aria-label="加入预览" aria-live="polite" className={css.review}>
        <strong>加入预览</strong>
        {current?.error ? <Alert type="error" showIcon message={current.error} action={<Button size="small" onClick={() => {
          setResult(undefined);
          setRetry((x) => x + 1);
        }}>重新预览</Button>} /> : !preview ? request ? <Spin size="small" /> : <span className={css.muted}>请先确认目标名单</span> : <>
          <div className={css.metrics}>
            {[["新建门店", preview.created], ["复用门店", preview.linked], ["已在名单", preview.already_in_list], ["跳过", preview.skipped]].map(([label, n]) =>
              <div key={label}><span>{label}</span><b>{n}</b></div>)}
          </div>
          {changed ? <Alert showIcon type="warning" message={`当前范围变为 ${preview.total} 家。请关闭并重新筛选后再加入。`} /> :
            <div>本次加入 <strong>{preview.selected} 家</strong>，保留已有负责人和沟通历史。</div>}
          {preview.skipped_reason && <div className={css.muted}>{preview.skipped_reason}</div>}
          {!!owners.length && <div className={css.muted}>保留原分配 · {owners.join("、")}</div>}
          {owner && <div>分配给 {owner} · {preview.unassigned} 家</div>}
          {!!preview.already_in_list && <Space wrap>
            <Button disabled={pending || changed} onClick={showExisting}>在原名单查看这 {preview.already_in_list} 家</Button>
            <Button disabled={pending} type="link" onClick={() => router.push(salesListUrl(key))}>查看整份名单</Button>
          </Space>}
        </>}
      </section>
    </>}
  </Drawer>;
}
