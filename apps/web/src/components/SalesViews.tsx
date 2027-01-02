"use client";
import { useEffect, useState } from "react";
import { Button, Dropdown, Input, Modal, message } from "antd";
import { DownOutlined } from "@ant-design/icons";
import { afterCommit } from "@/lib/after-commit";
import { viewParams } from "@/lib/sales-workspace";

type View = { name: string; query: string };
export default function SalesViews({ user, current, apply, subset }: {
  user: string; current: string; apply: (params: URLSearchParams) => void; subset?: string;
}) {
  const key = "beacon-sales-views:" + user;
  const [views,setViews] = useState<View[]>([]);
  const [editing,setEditing] = useState(false);
  const [name,setName] = useState("");
  useEffect(() => afterCommit(() => {
    try {
      const value = JSON.parse(localStorage.getItem(key) || "[]");
      if (Array.isArray(value)) setViews(value.filter(v => typeof v?.name==="string" && typeof v.query==="string"));
    } catch { setViews([]); }
  }), [key]);
  const save = (items: View[]) => {
    try { localStorage.setItem(key,JSON.stringify(items)); setViews(items); return true; }
    catch { message.error("浏览器存储不可用，未保存视图"); return false; }
  };
  const query = viewParams(new URLSearchParams(current));
  const active = views.find(v => v.query === query);
  return <>
    <Dropdown trigger={["click"]} menu={{ items: [
      {key:"attention", label:"优先处理回复与异常"},
      {key:"email", label:"有邮箱 · 未联系"},
      {key:"followEmail", label:"已发邮件 · 未用 WhatsApp · 超过 3 天未回复"},
      ...views.map((v,i)=>({key:String(i),label:v.name})),
      {type:"divider"},
      {key:"manage",label:"保存与管理视图"},
    ], onClick: ({key}) => {
      if (key === "manage") { setName(""); setEditing(true); return; }
      const preset = new URLSearchParams();
      const batch = new URLSearchParams(current).get("batch");
      if (batch) preset.set("batch",batch);
      if (key === "attention") {
        preset.set("follow","needs_attention"); preset.set("sort","follow_up"); preset.set("dir","asc");
      } else if (key==="email") {
        preset.set("channel","email"); preset.set("follow","uncontacted");
      } else if (key === "followEmail") {
        preset.set("touch_channel", "email");
        preset.set("untouched_channel", "whatsapp");
        preset.set("touch_state", "overdue");
        preset.set("sort", "follow_up");
        preset.set("dir", "asc");
      } else { apply(new URLSearchParams(views[Number(key)].query)); return; }
      apply(preset);
    }}}>
      <Button disabled={!!subset}>{active?.name || "常用视图"} <DownOutlined /></Button>
    </Dropdown>
    <Modal open={editing} title="保存与管理视图" okText="保存当前筛选" cancelText="关闭"
      okButtonProps={{disabled:!name.trim() || views.some(v => v.name === name.trim())}}
      onCancel={()=>setEditing(false)} onOk={()=>{
        if(save([...views,{name:name.trim(),query}])) {setEditing(false);message.success("已在当前浏览器保存");}
      }}>
      <p>保留名单、筛选条件和排序。搜索文字、勾选和联系方式不会存入视图。</p>
      <Input aria-label="视图名称" maxLength={18} value={name} placeholder="例如　本周外卖店" onChange={e=>setName(e.target.value)} />
      {views.map((v,i)=><div className="sales-heading" key={v.name} style={{marginTop:12}}>
        {v.name}<Button type="link" danger onClick={()=>save(views.filter((_,n)=>n!==i))}>移除</Button>
      </div>)}
    </Modal>
  </>;
}
