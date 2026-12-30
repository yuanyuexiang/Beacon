"use client";
import AiSettings from "@/components/AiSettings";
import AiObservations from "@/components/AiObservations";
import { Alert, Card, Select, Tag, Typography } from "antd";
import { useCallback, useEffect, useMemo, useState } from "react";
import OutreachProfileSettings from "@/components/OutreachProfileSettings";
import LeadPolicySettings from "@/components/LeadPolicySettings";
import PlacesSettings from "@/components/PlacesSettings";
import GmailSettings from "@/components/GmailSettings";
import { HeroBand } from "@/components/ui";
import { SettingsState } from "@/components/SettingsState";

const groups = [
  { title: "业务设置", items: [{ key: "profile", label: "我们的服务", note: "AI 起草使用的真实服务资料" }, { key: "screen", label: "客户筛选与核验", note: "筛选规则及自动核验设置" }, { key: "data", label: "数据补充", note: "来源查询与结果复用" }] },
  { title: "AI 设置", items: [{key: "ai", label: "AI 模型", note: "模型连接、用途分配与调用记录"}] },
  { title: "触达方式与连接", items: [{ key: "gmail", label: "邮件 · Gmail", note: "邮箱授权、测试与发送" }] },
  { title: "帮助说明", items: [{ key: "guide", label: "操作指南", note: "从建立名单到沟通跟进" }, { key: "faq", label: "常见问题", note: "缺项、重试与授权" }, { key: "technical", label: "技术文档", note: "部署与接口参考" }] },
];
const items = groups.flatMap(g => g.items);
const valid = (key: string | null) => items.some(i => i.key === key);
function Help({ section }: { section: string }) {
  if (section === "technical") return <><AiObservations /><Card title="技术文档"><Typography.Paragraph>接口文档供开发与运维人员查阅；日常业务操作无需配置接口。</Typography.Paragraph><a href="/api/docs" target="_blank" rel="noreferrer">打开 API 接口文档 ↗</a><Typography.Paragraph style={{ marginTop: 20 }}>部署与授权手册随项目维护：docs/操作手册.md、docs/Gmail邮件服务.md。凭据由管理员在对应渠道配置。</Typography.Paragraph></Card></>;
  const rows = section === "faq" ? [
    ["没有菜单可以继续吗？", "可以上传其他渠道取得的菜单，也可以先生成询问菜单或负责人的消息。无需等待抓取成功。"],
    ["读取失败怎么办？", "展开任务中的具体原因，修复网络或来源问题后只重试未完成项。已有结果保留，名单可继续使用。"],
    ["逐条联系客户需要先核验吗？", "有有效联系方式即可准备触达，无需先运行 AI 或补填联系依据。请预览并确认收件人和消息内容。已拒收、标为不应联系或无效的联系方式不可用。"],
    ["连接成功会自动发送吗？", "不会。Gmail 邮件和手机触达都需在完整预览中确认；批量队列另有开关，未确认的内容不会因此自动发送。"],
  ] : [
    ["1 · 建立名单与同步", "从门店池选店加入名单。同步 Overture 和 Google Places 时自动记录可识别的联系方式，归属不明的号码留待核对。"],
    ["2 · 完善客户资料", "在名单中直接查看已记录的联系方式。点「查找联系方式」可进一步从官网补充邮箱、电话和社媒账号。AI 推荐和核验结果可供参考。"],
    ["3 · 菜单与触达消息", "从官网、单家 Maps 获取或手动上传菜单，分析后核对事实；AI 结合服务资料和已核对信息起草消息，无菜单时可先询问菜单。"],
    ["4 · 确认发送", "选择联系方式并编辑消息，草稿自动保存。点击预览，核对完整内容后确认发送；其余渠道确认后打开联系入口并回填结果。"],
    ["5 · 沟通跟进", "在客户沟通中查看记录、回填结果；回复暂停相关任务，拒绝或退订进入抑制名单。"],
  ];
  return <Card title={section === "faq" ? "常见问题" : "操作指南"}>{rows.map(([title, text]) => <section key={title} style={{ marginBottom: 24 }}><Typography.Title level={5}>{title}</Typography.Title><Typography.Paragraph>{text}</Typography.Paragraph></section>)}</Card>;
}

export default function SettingsPage() {
  const [active, setActive] = useState<string>();
  const [visited, setVisited] = useState<string[]>([]);
  const [dirtyRows, setDirtyRows] = useState<Record<string, boolean>>({});
  const [statuses, setStatuses] = useState<Record<string, string>>({});
  const dirty = useCallback((key: string, value: boolean) => setDirtyRows(old => old[key] === value ? old : { ...old, [key]: value }), []);
  const status = useCallback((key: string, value: string) => setStatuses(old => old[key] === value ? old : { ...old, [key]: value }), []);
  const context = useMemo(() => ({ dirty, status }), [dirty, status]);
  const show = useCallback((key: string) => { setActive(key); setVisited(old => old.includes(key) ? old : [...old, key]); }, []);
  useEffect(() => {
    const restore = () => {
      const p = new URLSearchParams(window.location.search);
      const key = p.has("gmail") ? "gmail" : p.has("meta") ? "meta" : p.get("section");
      let remembered: string | null = null;
      try { remembered = sessionStorage.getItem("beacon-settings-section"); } catch { /* storage unavailable */ }
      show(valid(key) ? key! : valid(remembered) ? remembered! : "profile");
    };
    restore(); window.addEventListener("popstate", restore);
    return () => window.removeEventListener("popstate", restore);
  }, [show]);
  const changed = Object.values(dirtyRows).some(Boolean);
  useEffect(() => {
    if (!changed) return;
    const unload = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    const leave = (e: MouseEvent) => {
      const link = (e.target as Element)?.closest("a");
      if (!link || link.target === "_blank") return;
      const url = new URL(link.href, window.location.href);
      if (url.pathname !== "/settings" && !window.confirm("设置中有未保存的修改，离开后将丢失。是否离开？")) { e.preventDefault(); e.stopPropagation(); }
    };
    window.addEventListener("beforeunload", unload); document.addEventListener("click", leave, true);
    return () => { window.removeEventListener("beforeunload", unload); document.removeEventListener("click", leave, true); };
  }, [changed]);
  const choose = (key: string) => {
    show(key);
    const url = new URL(window.location.href); url.searchParams.set("section", key); url.searchParams.delete("gmail"); url.searchParams.delete("gmail_error"); url.searchParams.delete("meta");
    window.history.pushState(null, "", url);
    try { sessionStorage.setItem("beacon-settings-section", key); } catch { /* storage unavailable */ }
  };
  const policyVisited = visited.includes("screen") || visited.includes("data");
  const badge = (key: string) => {
    const dirtyKey = key === "screen" || key === "data" ? "policy" : key;
    if (dirtyRows[dirtyKey] || (key === "data" && dirtyRows.places)) return "未保存";
    return statuses[key] || (["gmail", "meta"].includes(key) ? "未检查" : "");
  };
  return <SettingsState.Provider value={context}>
    <HeroBand kicker="SETTINGS" title="设置" subtitle="管理业务策略与渠道连接，按分类查看配置和操作说明。" />
    <div className="settings-workspace">
      <nav className="settings-categories" aria-label="设置分类">{groups.map(group => <div key={group.title} className="settings-group"><h2>{group.title}</h2>{group.items.map(item => <button key={item.key} type="button" aria-current={active === item.key ? "page" : undefined} onClick={() => choose(item.key)}><span>{item.label}{badge(item.key) && <Tag>{badge(item.key)}</Tag>}</span><small>{item.note}</small></button>)}</div>)}</nav>
      <div className="settings-mobile"><Select aria-label="设置分类" value={active} onChange={choose} style={{ width: "100%" }} options={groups.map(g => ({ label: g.title, options: g.items.map(i => ({ value: i.key, label: i.label })) }))} /></div>
      <main className="settings-detail" aria-label="当前设置">
        {changed && <Alert type="info" showIcon message="有未保存的修改；切换分类会保留当前输入，离开或刷新前请保存。" style={{ marginBottom: 16 }} />}
        {!active && <p>正在打开设置…</p>}
        {visited.includes("profile") && <div hidden={active !== "profile"}><OutreachProfileSettings /></div>}
        {visited.includes("data") && <div hidden={active !== "data"}><PlacesSettings /></div>}
        {policyVisited && <div hidden={active !== "screen" && active !== "data"}><LeadPolicySettings section={active === "data" ? "data" : "screen"} /></div>}
        {visited.includes("ai") && <div hidden={active !== "ai"}><AiSettings /></div>}
        {visited.includes("gmail") && <div hidden={active !== "gmail"}><GmailSettings /></div>}
        {active && ["guide", "faq", "technical"].includes(active) && <Help section={active} />}
      </main>
    </div>
  </SettingsState.Provider>;
}
