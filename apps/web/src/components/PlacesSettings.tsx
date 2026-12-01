"use client";

import { Alert, Button, Card, Input, Space, Tag, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { afterCommit } from "@/lib/after-commit";
import { api, json } from "@/lib/api";
import { useSettingsDraft } from "./SettingsState";

type PlacesStatus = {
  source: "web" | "environment" | "unconfigured";
  version: string | null;
};

const endpoint = "/api/google-places/settings";
const labels: Record<PlacesStatus["source"], string> = {
  web: "使用网页配置",
  environment: "使用服务器配置",
  unconfigured: "未配置",
};

export default function PlacesSettings() {
  const [status, setStatus] = useState<PlacesStatus>();
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState<"load" | "test" | "save">();
  const active = useRef(false);
  const [notice, setNotice] = useState<{ type: "success" | "error"; message: string }>();
  const cleanKey = key.trim();
  useSettingsDraft("places", key !== "");

  const run = useCallback(async (action: "load" | "test" | "save", work: () => Promise<void>) => {
    if (active.current) return;
    active.current = true;
    setBusy(action);
    setNotice(undefined);
    try {
      await work();
    } catch (error) {
      setNotice({ type: "error", message: (error as Error).message });
    } finally {
      active.current = false;
      setBusy(undefined);
    }
  }, []);

  const load = useCallback(() => run("load", async () => {
    setStatus(await api<PlacesStatus>(endpoint));
  }), [run]);

  useEffect(() => afterCommit(() => { void load(); }), [load]);

  const test = () => run("test", async () => {
    await api(endpoint + "/test", json(cleanKey ? { key: cleanKey } : {}));
    setNotice({
      type: "success",
      message: cleanKey ? "新 Key 测试通过，可以保存。" : "当前 Key 测试通过。",
    });
  });

  const save = () => run("save", async () => {
    if (!status || !cleanKey) return;
    const next = await api<PlacesStatus>(endpoint, json({ key: cleanKey, version: status.version }, "PUT"));
    setStatus(next);
    setKey("");
    setNotice({ type: "success", message: "Key 已通过验证并生效。" });
  });

  return (
    <Card title="Google Places" extra={
      <Button loading={busy === "load"} disabled={!!busy} onClick={() => void load()}>刷新状态</Button>
    } style={{ marginBottom: 24 }}>
      <Typography.Paragraph>
        {status ? <Tag color={status.source === "unconfigured" ? "default" : "blue"}>{labels[status.source]}</Tag> : busy === "load" ? "正在读取配置状态" : "配置状态暂不可用"}
      </Typography.Paragraph>
      <Typography.Paragraph type="secondary">
        填写客户自己在 Google Cloud 创建的 Places API (New) Key。保存时会验证新 Key，通过后用于后续查询。测试使用一条示例搜索，计入 Google Places 用量。
      </Typography.Paragraph>
      <Typography.Paragraph>
        <label htmlFor="places-api-key">Google Places API Key</label>
        <Input.Password
          id="places-api-key"
          autoComplete="new-password"
          visibilityToggle={false}
          placeholder={status?.source === "unconfigured" ? "输入 API Key" : "输入新的 API Key"}
          value={key}
          maxLength={256}
          disabled={!status || !!busy}
          onChange={event => { setKey(event.target.value); setNotice(undefined); }}
          style={{ display: "block", marginTop: 8, maxWidth: 480 }}
        />
      </Typography.Paragraph>
      {notice && <Alert showIcon type={notice.type} message={notice.message} style={{ marginBottom: 16 }} />}
      <Space wrap>
        <Button
          loading={busy === "test"}
          disabled={!!busy || !status || (!cleanKey && status.source === "unconfigured")}
          onClick={() => void test()}
        >{cleanKey ? "测试新 Key" : "测试当前连接"}</Button>
        <Button type="primary" loading={busy === "save"} disabled={!!busy || !status || !cleanKey}
          onClick={() => void save()}>验证并保存</Button>
      </Space>
    </Card>
  );
}
