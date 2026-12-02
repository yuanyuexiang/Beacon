"use client";

import { Alert, Button, Checkbox, DatePicker, Form, Input, Radio } from "antd";
import type { Dayjs } from "dayjs";
import { useState } from "react";
import { api, json } from "@/lib/api";

type Resolution = {
  status: "not_sent" | "sent";
  next_mode: "manual" | "mobile";
  reason: string;
  sent_at?: Dayjs;
  confirmed: boolean;
};

export default function LegacyMetaResolution({ deliveryId, canSwitch, supportsPhone, onResolved }: {
  deliveryId: string;
  canSwitch: boolean;
  supportsPhone: boolean;
  onResolved: () => Promise<void>;
}) {
  const [form] = Form.useForm<Resolution>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const status = Form.useWatch("status", form);

  const resolve = async (value: Resolution) => {
    setBusy(true);
    setError(undefined);
    try {
      await api(`/api/outreach/legacy/deliveries/${deliveryId}/resolve`, json({
        status: value.status,
        reason: value.reason.trim(),
        confirmed: value.confirmed,
        ...(value.status === "sent" ? { sent_at: value.sent_at?.toISOString() } :
          canSwitch ? { next_mode: value.next_mode } : {}),
      }));
      await onResolved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return <Form form={form} layout="vertical" initialValues={{ next_mode: "manual" }}
    onFinish={resolve} disabled={busy} style={{ marginTop: 16 }}>
    {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
    <Form.Item name="status" label="在平台核对的结果" rules={[{ required: true, message: "请选择核对结果" }]}>
      <Radio.Group options={[{ value: "sent", label: "已发出" }, { value: "not_sent", label: "未发出" }]} />
    </Form.Item>
    {status === "sent" && <Form.Item name="sent_at" label="实际发送时间" rules={[{ required: true }]}>
      <DatePicker showTime />
    </Form.Item>}
    {status === "not_sent" && canSwitch && <Form.Item name="next_mode" label="后续执行方式">
      <Radio.Group options={[
        { value: "manual", label: "人工执行" },
        ...(supportsPhone ? [{ value: "mobile", label: "手机执行" }] : []),
      ]} />
    </Form.Item>}
    <Form.Item name="reason" label="核对依据" rules={[{
      required: true, min: 10, transform: (value: string | undefined) => value?.trim(),
      message: "请至少填写 10 个字，说明在哪个会话核对了哪些记录",
    }]}>
      <Input.TextArea rows={3} maxLength={1000} />
    </Form.Item>
    <Form.Item name="confirmed" valuePropName="checked" rules={[{
      validator: (_, checked) => checked ? Promise.resolve() : Promise.reject(new Error("请确认已核对平台记录")),
    }]}>
      <Checkbox>我已在原平台核对实际发送结果</Checkbox>
    </Form.Item>
    <Button type="primary" htmlType="submit" loading={busy}>保存核对结果</Button>
  </Form>;
}
