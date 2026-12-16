"use client";
import { Alert, Card, Col, Row, Typography } from "antd";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { TODAY } from "@/lib/desk";

export default function Today() {
  const [counts, setCounts] = useState<Record<string,number>>();
  const [error, setError] = useState(false);
  useEffect(() => {
    let active=true;
    const load = () => {
      if (!document.hidden) void api<Record<string,number>>("/api/communication/today")
        .then(data=>{ if(active) {setCounts(data); setError(false);} })
        .catch(()=>{ if(active) setError(true); });
    };
    load();
    const timer=setInterval(load,60000);
    window.addEventListener("focus",load);
    return () => { active=false; clearInterval(timer); window.removeEventListener("focus",load); };
  },[]);
  return <section aria-label="今日工作" style={{marginBottom:24}}>
    <Typography.Title level={4}>今日工作 <Typography.Text type="secondary" style={{fontSize:13}}>全部可见名单 · 按客户去重</Typography.Text></Typography.Title>
    {error ? <Alert type="warning" showIcon message="今日工作暂时无法读取" action={<Link href="/tasks">查看客户沟通</Link>} /> :
      <Row gutter={[12,12]}>{TODAY.map(({value,label,hint}) => <Col xs={12} md={8} xxl={4} key={value}>
        <Link href={`/tasks?focus=${value}`}><Card hoverable size="small">
          <div style={{display:"flex",justifyContent:"space-between",alignItems:"center"}}>
            <b>{label}</b><strong style={{fontSize:24,color:counts?.[value] && ["mobile","unknown"].includes(value) ? "#cf010e" : undefined}}>{counts?.[value] ?? "—"}</strong>
          </div>
          <Typography.Text type="secondary" style={{fontSize:12}}>{hint}</Typography.Text>
        </Card></Link>
      </Col>)}</Row>}
  </section>;
}
