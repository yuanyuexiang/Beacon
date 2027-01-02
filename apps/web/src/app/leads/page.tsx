"use client";
import { afterCommit } from "@/lib/after-commit";
import { displayTime } from "@/components/LeadTimes";
import LeadCompleteness from "@/components/LeadCompleteness";
import { UserIdentity } from "@/components/UserAvatar";
import { Alert, Button, Card, Collapse, Descriptions, Drawer, Form, Grid, Input, Modal, Radio, Select, Space, Steps, Switch, Table, Tag, Typography, Upload, message } from "antd";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import ManualLead from "@/components/ManualLead";
import EnrichmentHistory from "@/components/EnrichmentHistory";
import LeadAssignment, { AssignmentReturn } from "@/components/LeadAssignment";
import WebsiteReview, { ResearchLead } from "@/components/WebsiteReview";
import PrepareOutreach from "@/components/PrepareOutreach";
import { ListSummary, leadNextAction, leadPriority } from "@/lib/lead-list";
import { PROGRESS, Progress, taskLink } from "@/lib/communication";
import { useOperator } from "@/lib/auth";
import { type EnrichPhase, enrichmentRequest, usageLabel, etaLabel, SOURCE_SYNC_DESCRIPTION, WEBSITE_LOOKUP_HINT } from "@/lib/list-workflow";
import { api, json } from "@/lib/api";
import { CheckCircleOutlined, ContactsOutlined, DownOutlined, FileSearchOutlined, PlusOutlined, ReloadOutlined, SettingOutlined, ShopOutlined } from "@ant-design/icons";
import { BRAND, HeroBand, SCREEN_ZH, ScreenTag, StatCard } from "@/components/ui";
import { ContactCell, ContactDrawer } from "@/components/SalesContacts";
import { LeadProgressCell } from "@/components/LeadProgressCell";
import { TouchFilterButton, TouchFilterTags } from "@/components/TouchFilters";
import SalesViews from "@/components/SalesViews";
import SalesScopePicker from "@/components/SalesScope";
import { CONTACT_VIEWS, CONTACT_FILTERS, SCAN_STATES, makeScope, fixedRange, parseSubset,
  readTouchFilters, type TouchFilters, type ContactStats, type SalesScope, type Scope } from "@/lib/sales-workspace";
import { channelLabel, label } from "@/lib/format";
import { ListWorkflow, workflowUnfinished, workflowBlocksActions, WORKFLOW_TITLES, workflowSummary, contactFailureLabel, getAllBatchLeads } from "@/lib/list-workflow";

type Batch = { id: string; batch_key: string; country: string; region: string | null; source_name: string; business_type?: string | null; candidate_count: number | null };
type Lead = ResearchLead & { assignment_return?: AssignmentReturn | null; list_summary?: ListSummary | null; assigned_to?: string | null; communication_progress?: Progress; operating_type?: { category: string; reason: string }; google_enrichment?: { status: string }; business_type_id?: number | null; business_type_name?: string | null; inspection_pending?: boolean; created_at?: string; updated_at?: string; id: string; source_key: string; name: string; postcode: string | null; website: string | null; screening_class: string; screening_reason: string | null; contact_count: number };
type Authority = { id: number; name: string; region: string | null; count: number | null; pool_count: number; last_success_at: string | null; type_versions: Record<string, unknown> };
type DeletePreview = { unresolved_deliveries?: number; batch_key: string; leads_in_batch: number; leads_deleted: number; leads_kept_other_batches: number; leads_kept_suppressed: number; menu_assets: number; analyses: number; content_pieces: number; contacts: number; tasks: number; tasks_sent: number; events: number; import_runs: number; batch_runs: number; cost_entries: number };

type CreateValues = { batch_key?: string; region?: string; notes?: string; exclude_awaiting?: boolean; business_type_ids?: number[] };
const BUSINESS_TYPES = [{ value: 1, label: "餐厅、咖啡馆、食堂" }, { value: 7844, label: "外卖店、三明治店" }, { value: 7843, label: "酒吧、Pub、夜店" }];
const businessLabel = (id?: number | null, name?: string | null) => BUSINESS_TYPES.find((t) => t.value === id)?.label || name || "未记录";
const listName = (region?: string) => `${(region || "名单").slice(0, 35)}-${new Date().toISOString().replace(/[-:TZ.]/g, "").slice(0, 17)}`;

const SCREENING = ["unchecked", "candidate", "unknown", "excluded_cafe", "excluded_chain", "excluded_canteen", "excluded_community", "excluded_institution", "excluded_pub", "excluded_closed", "excluded_other"];

const channelOptions = CONTACT_FILTERS.flatMap(channel => {
  const title = ({email:"邮箱", social:"社媒", other_social:"其他社媒"} as Record<string,string>)[channel] || channelLabel(channel);
  return [{value:channel,label:"有"+title}, {value:"missing:"+channel,label:"缺"+title}];
});

const metricStyles = {
  total: { icon: <ShopOutlined />, color: BRAND.red },
  recorded: { icon: <ContactsOutlined />, color: "#3266b2" },
  selectable: { icon: <CheckCircleOutlined />, color: "#15803d" },
  pending: { icon: <FileSearchOutlined />, color: "#c2700a" },
};

function LeadsInner() {
  const sp = useSearchParams();
  const screens = Grid.useBreakpoint();
  const { me } = useOperator();
  const canWrite = me?.role === "admin" || me?.role === "director" || me?.role === "member";
  const canManage = me?.role === "admin" || me?.role === "director";
  const [ownerView, setOwnerView] = useState(sp.get("ownerView") || "all");
  const [ownerFilter, setOwnerFilter] = useState<string | undefined>(sp.get("owner") || undefined);
  const router = useRouter();
  const [mounted, setMounted] = useState(false);
  useEffect(() => afterCommit(() => { setMounted(true); }), []);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [batchKey, setBatchKey] = useState<string | undefined>(sp.get("batch") || undefined);
  const [subset,setSubset] = useState(sp.has("subset") ? sp.get("subset") || "invalid" : undefined);
  const [channel,setChannel] = useState(sp.get("channel") || undefined);
  const [contact,setContact] = useState(sp.get("contact") || undefined);
  const [follow,setFollow] = useState(sp.get("follow") || undefined);
  const [touch, setTouch] = useState(() => readTouchFilters(sp));
  const applyTouch = (filters: TouchFilters) => { setTouch(filters); setListPage(1); };
  const hasTouchFilters = Object.keys(touch).length > 0;
  const compact = screens.md === false;
  const [expandedFilters,setExpandedFilters] = useState(false);
  const [more,setMore] = useState(false);
  const [contactId,setContactId] = useState<string>();
  const [scope,setScope] = useState<SalesScope>();
  const [choice,setChoice] = useState<Scope>();
  const [operation,setOperation] = useState<"export" | "prepare">();
  const [exporting,setExporting] = useState(false);
  const subsetIds = useMemo(() => {
    if (!subset || !me?.id || !mounted) return null;
    try { return parseSubset(sessionStorage.getItem("beacon-pool:"+me.id+":"+subset), batchKey); }
    catch { return null; }
  }, [batchKey, subset, me, mounted]);
  const [missing, setMissing] = useState<string | undefined>(sp.get("missing") || undefined);
  const [order, setOrder] = useState({key:sp.get("sort") || "updated_at", desc:sp.get("dir") !== "asc"});
  type PageData = { touch_filters_supported?: boolean; items: Lead[]; all_ids:string[]; matching_ids:string[]; offset:number; owners:string[]; contact_stats?:ContactStats; stats:{total:number;website:number;candidate:number;unchecked:number} };
  const [result, setResult] = useState<{key:string; page:PageData | Lead[]}>();
  const [listError, setListError] = useState<string>();
  const requestId = useRef(0);
  const [businessType, setBusinessType] = useState<number | undefined>(Number(sp.get("type")) || undefined);
  const [screen, setScreen] = useState<string | undefined>(sp.get("screen") || undefined);
  const [q, setQ] = useState(sp.get("q") || "");
  const [listPage, setListPage] = useState(Number(sp.get("page")) || 1);
  const [pageSize, setPageSize] = useState(Number(sp.get("pageSize")) || 50);
  const selectionKey = JSON.stringify(["beacon-sales", me?.id, batchKey, subset]);
  const [storedSelection, setStoredSelection] = useState<{key:string;ids:string[]}>();
  const selectedRows = useMemo(() => storedSelection?.key === selectionKey ? storedSelection.ids : [], [storedSelection,selectionKey]);
  useEffect(() => afterCommit(() => {
    try {
      const ids = JSON.parse(sessionStorage.getItem(selectionKey) || "[]");
      setStoredSelection({key:selectionKey, ids:Array.isArray(ids) ? ids.filter(id=>typeof id==="string") : []});
    } catch { setStoredSelection({key:selectionKey,ids:[]}); }
  }), [selectionKey]);
  const selectRows = (keys: React.Key[]) => {
    const ids = Array.from(new Set(keys.map(String)));
    setStoredSelection({key:selectionKey,ids});
    try { sessionStorage.setItem(selectionKey, JSON.stringify(ids)); }
    catch { message.warning("勾选仅在当前页面有效"); }
  };
  const [prepareOpen, setPrepareOpen] = useState(false);
  const [loadedRun, setContactRun] = useState<{ key: string; totals: Record<string, number>; jobs: { id: string; lead_id: string; step: string; status: string; error: string | null; contact_result?: { recorded?: number; page_errors?: { url?: string; error: string }[] } | null }[] } | null>(null);
  const [contactError, setContactError] = useState<string>();
  const [prepareLeadIds, setPrepareLeadIds] = useState<string[] | null>(null);
  const locationParams = new URLSearchParams(touch);
  if (batchKey) locationParams.set("batch", batchKey);
  if (subset) locationParams.set("subset",subset);
  if (channel) locationParams.set("channel",channel);
  if (contact) locationParams.set("contact",contact);
  if (follow) locationParams.set("follow",follow);
  if (missing) locationParams.set("missing",missing);
  if (ownerFilter) locationParams.set("owner",ownerFilter);
  if (ownerView !== "all") locationParams.set("ownerView",ownerView);
  if (order.key !== "updated_at" || !order.desc) { locationParams.set("sort",order.key); locationParams.set("dir",order.desc ? "desc":"asc"); }
  if (q) locationParams.set("q", q);
  if (businessType) locationParams.set("type", String(businessType));
  if (screen) locationParams.set("screen", screen);
  if (listPage > 1) locationParams.set("page", String(listPage));
  if (pageSize !== 50) locationParams.set("pageSize", String(pageSize));
  const returnTo = `/leads${locationParams.size ? `?${locationParams}` : ""}`;
  const [authorities, setAuthorities] = useState<Authority[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [manualOpen, setManualOpen] = useState(false);
  const [newOpen, setNewOpen] = useState(false);
  const [buildOpen, setBuildOpen] = useState(false);
  const [cancelTarget, setCancelTarget] = useState<{ key: string; id: string }>();
  const [cancelling, setCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<string>();
  const [authFailed, setAuthFailed] = useState(false);
  const [authoritiesLoading, setAuthoritiesLoading] = useState(false);
  const [delOpen, setDelOpen] = useState(false);
  const [delPreview, setDelPreview] = useState<DeletePreview | null>(null);
  const [delConfirm, setDelConfirm] = useState("");
  const [delBusy, setDelBusy] = useState(false);
  const [fsaForm] = Form.useForm();
  const [createForm] = Form.useForm<CreateValues>();
  const [createMethod, setCreateMethod] = useState<"auto" | "csv" | "empty">("auto");
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [creating, setCreating] = useState(false);
  const [workflow, setWorkflow] = useState<ListWorkflow | null>(null);
  const [workflowLoading, setWorkflowLoading] = useState(true);
  const [workflowLoadError, setWorkflowLoadError] = useState(false);
  const [enrichPhase, setEnrichPhase] = useState<EnrichPhase>("sync");
  const [mode, setMode] = useState<"enrich" | "append" | "progress">("enrich");
  const activeKey = useRef(batchKey);
  useEffect(() => { activeKey.current = batchKey; }, [batchKey]);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const locked = !canManage || creating || !!busy || workflowLoading || workflowLoadError || workflowBlocksActions(workflow);
  const generatedName = useRef("");
  useEffect(() => { if (newOpen) createForm.resetFields(); }, [newOpen, createForm]);
  const err = (e: Error) => message.error(e.message);
  // 地区取自 FSA 地方当局名录；接口不可用时退回手工输入
  const applyView = (params: URLSearchParams) => {
    setBatchKey(params.get("batch") || undefined);
    setSubset(params.get("subset") || undefined);
    setChannel(params.get("channel") || undefined);
    setContact(params.get("contact") || undefined);
    setFollow(params.get("follow") || undefined);
    setTouch(readTouchFilters(params));
    setBusinessType(Number(params.get("type")) || undefined);
    setMissing(params.get("missing") || undefined);
    setOwnerView(params.get("ownerView") || "all");
    setOwnerFilter(params.get("owner") || undefined);
    setScreen(params.get("screen") || undefined);
    setQ(""); setListPage(1); setContactId(undefined);
    setOrder({key:params.get("sort") || "updated_at",desc:params.get("dir")!=="asc"});
  };
  const selectBatch = (key?: string) => {
    applyView(new URLSearchParams(key ? {batch:key} : {})); setWorkflow(null);
  };
  const loadAuthorities = useCallback(() => {
    setAuthoritiesLoading(true);
    api<Authority[]>("/api/directory/regions").then((a) => { setAuthorities(a.filter((r) => !!r.last_success_at)); setAuthFailed(false); }).catch(() => { setAuthFailed(true); }).finally(() => setAuthoritiesLoading(false));
  }, []);

  const loadBatches = useCallback(() => api<Batch[]>("/api/batches").then((b) => { setBatches(b); }).catch(err), []);
  const query = new URLSearchParams({
    paged:"true",limit:String(pageSize),offset:String((listPage-1)*pageSize),sort:order.key,
    descending:String(order.desc),owner_view:me?.role==="member" ? "mine" : ownerView,
    ...(channel && {channel:channel.replace(/^missing:/,""),channel_missing:String(channel.startsWith("missing:"))}),
    ...touch,
    ...(contact && {contact_state:contact}), ...(follow && {follow_up:follow}),
    ...(ownerFilter && {owner:ownerFilter}),...(q && {q}),...(screen && {screening_class:screen}),
    ...(businessType && {business_type:String(businessType)}),...(missing && {missing}),
  }).toString();
  const scopeKey = JSON.stringify([me?.id,batchKey,subset,query]);
  const loadLeads = useCallback(async (key?: string) => {
    if (!me || activeKey.current !== key || (subset && !subsetIds)) return;
    const id=++requestId.current;
    setListError(undefined);
    try {
      const path = subsetIds ? "/api/leads/selection" : "/api/leads";
      const params = key ? "batch_key="+encodeURIComponent(key)+"&"+query : query;
      let page = await api<PageData | Lead[]>(path+"?"+params,subsetIds ? json({lead_ids:subsetIds}) : undefined);
      if (hasTouchFilters && (Array.isArray(page) || !page.touch_filters_supported)) {
        throw new Error("当前服务不支持触达筛选，请更新后端或清除触达条件");
      }
      // 老版服务返回数组时仍取完整名单，不能把一页误当成全选范围。
      if (Array.isArray(page) && (page.length >= pageSize || listPage > 1)) {
        if (!key || subset) throw new Error("请先更新后端以支持跨名单分页");
        page=await getAllBatchLeads<Lead>(key);
      }
      if (id!==requestId.current || activeKey.current!==key) return;
      setResult({key:scopeKey,page});
      if (!Array.isArray(page) && page.offset !== (listPage-1)*pageSize) setListPage(1+Math.floor(page.offset/pageSize));
    } catch(e) {
      if (id===requestId.current) {setResult(undefined); setListError((e as Error).message);}
    }
  }, [query,pageSize,listPage,me,subset,subsetIds,scopeKey,hasTouchFilters,setListError,setResult,setListPage]);
  const loaded=result?.key===scopeKey ? result.page : undefined;
  const pageData=Array.isArray(loaded) ? undefined : loaded;
  const leads=useMemo(() => Array.isArray(loaded) ? loaded : loaded?.items || [], [loaded]);
  const validSelection=useMemo(() => {
    const ids = new Set(pageData?.all_ids || leads.map(l=>l.id));
    return selectedRows.map(String).filter(id=>ids.has(id));
  },[pageData,leads,selectedRows]);
  useEffect(() => { loadBatches(); }, [loadBatches]);
  useEffect(() => afterCommit(() => { loadLeads(batchKey); }), [batchKey, loadLeads]);
  useEffect(() => { router.replace(returnTo, { scroll: false }); }, [returnTo, router]);
  const reloadPage = useRef(loadLeads);
  useEffect(() => { reloadPage.current = loadLeads; }, [loadLeads]);
  useEffect(() => {
    if (me?.role !== "member") return;
    // 交接后切回工作台时立即重查权限，持续工作时也定期移除已转交门店。
    const refresh = () => {
      if (document.hidden) return;
      void reloadPage.current(activeKey.current);
      void loadBatches();
    };
    window.addEventListener("focus", refresh);
    const timer = window.setInterval(refresh, 60000);
    return () => {
      window.removeEventListener("focus", refresh);
      window.clearInterval(timer);
    };
  }, [me?.role,loadBatches]);
  const workflowRefresh = useRef("");
  const loadWorkflow = useCallback(async (key: string) => {
    const task = await api<ListWorkflow | null>(`/api/batches/${encodeURIComponent(key)}/workflow`);
    if (activeKey.current === key) { setWorkflow(task); setWorkflowLoadError(false); const signature = task ? `${task.id}:${task.step}:${task.status}` : ""; if (task && (signature !== workflowRefresh.current || task.status === "running")) { workflowRefresh.current = signature; void reloadPage.current(key); } }
    return task;
  }, []);
  useEffect(() => afterCommit(() => {
    setWorkflow(null);
    setWorkflowLoadError(false);
    if (!batchKey || !canManage) { setWorkflowLoading(false); return; }
    setWorkflowLoading(true);
    loadWorkflow(batchKey).catch((e: Error) => { if (activeKey.current === batchKey) setWorkflowLoadError(true); err(e); }).finally(() => { if (activeKey.current === batchKey) setWorkflowLoading(false); });
  }), [batchKey, loadWorkflow, canManage]);
  useEffect(() => {
    if (!batchKey || creating || !canManage) return;
    const timer = setInterval(() => { if (!document.hidden) void loadWorkflow(batchKey).catch(() => {}); }, ["pending", "running"].includes(workflow?.status || "") ? 5000 : 60000);
    return () => clearInterval(timer);
  }, [batchKey, creating, loadWorkflow, workflow?.status,canManage]);
  const currentBatch = batches.find((b) => b.batch_key === batchKey);
  const appendAuthority = authorities.find((a) => a.name === currentBatch?.region);
  useEffect(() => afterCommit(() => {
    if (!buildOpen || mode !== "append") return;
    loadAuthorities();
    const ids = currentBatch?.business_type?.startsWith("fsa:") ? currentBatch.business_type.slice(4).split(",").map(Number).filter((id) => BUSINESS_TYPES.some((t) => t.value === id)) : [1];
    fsaForm.setFieldsValue({ exclude_awaiting: false, business_type_ids: ids.length ? ids : [1] });
  }), [buildOpen, mode, currentBatch?.business_type, fsaForm, loadAuthorities]);

  const executeWorkflow = async (key: string, task: ListWorkflow) => {
    setCreating(true);
    setMode("progress");
    setBuildOpen(true);
    setWorkflow(task);
    try {
      const next = await api<ListWorkflow>(`/api/batches/${encodeURIComponent(key)}/workflow/${task.id}/resume`, { method: "POST" });
      if (alive.current && activeKey.current === key) setWorkflow(next);
    } catch (e) {
      err(e as Error);
      await loadWorkflow(key).catch(() => {});
    } finally {
      if (alive.current) { setCreating(false); loadLeads(key); loadBatches(); }
    }
  };
  const startWorkflow = async (kind: "enrich" | "append", values?: CreateValues) => {
    if (!batchKey || (kind === "enrich" && !actionIds.length)) return;
    const key = batchKey;
    setCreating(true);
    try {
      const request = kind === "enrich" ? enrichmentRequest(enrichPhase, actionIds) : {
        kind, phase: "sync", authority_id: appendAuthority?.id, authority_name: currentBatch?.region,
        business_type_ids: values?.business_type_ids || [1], sample_n: null, exclude_awaiting: values?.exclude_awaiting ?? false,
      };
      const task = await api<ListWorkflow>(`/api/batches/${encodeURIComponent(key)}/workflow`, json(request));
      await executeWorkflow(key, task);
    } catch (e) { err(e as Error); } finally { setCreating(false); }
  };
  const cancelWorkflow = () => {
    if (!batchKey || !workflow) return;
    setCancelError(undefined);
    setCancelTarget({ key: batchKey, id: workflow.id });
  };
  const confirmCancelWorkflow = async () => {
    if (!cancelTarget || cancelling) return;
    const { key, id } = cancelTarget;
    setCancelling(true);
    setCancelError(undefined);
    try {
      const task = await api<ListWorkflow>(`/api/batches/${encodeURIComponent(key)}/workflow/${id}/cancel`, { method: "POST" });
      if (activeKey.current === key) { setWorkflow(task); setBuildOpen(false); }
      setCancelTarget(undefined);
      message.success("任务已结束，已有结果保留");
    } catch (e) {
      setCancelError((e as Error).message || "结束任务失败，请重试");
    } finally { setCancelling(false); }
  };
  const createBatch = async (v: CreateValues) => {
    const authority = authorities.find((a) => a.name === v.region);
    if (createMethod === "auto" && !authority) return message.error("请选择已同步的门店池地区；可先到门店池同步，或改为导入 CSV。");
    if (createMethod === "csv" && !csvFile) return message.error("请先选择 CSV 文件");
    const key = v.batch_key?.trim() || listName(v.region);
    const metadata = { batch_key: key, region: v.region, notes: v.notes, country: "GB", source_name: createMethod === "auto" ? "fsa" : createMethod === "csv" ? "csv" : "manual", source_licence: createMethod === "auto" ? "OGL-3.0" : null };
    setCreating(true);
    try {
      if (createMethod === "auto") {
        const result = await api<{ workflow: ListWorkflow }>("/api/lists", json({ ...metadata, workflow: { kind: "create", authority_id: authority!.id, authority_name: authority!.name, business_type_ids: v.business_type_ids || [1], sample_n: null, exclude_awaiting: v.exclude_awaiting ?? false } }));
        activeKey.current = key;
        selectBatch(key);
        setNewOpen(false);
        loadBatches();
        await executeWorkflow(key, result.workflow);
      } else {
        await api("/api/batches", json(metadata));
        activeKey.current = key;
        selectBatch(key);
        setNewOpen(false);
        if (createMethod === "csv") {
          const fd = new FormData(); fd.append("batch_key", key); fd.append("file", csvFile!);
          const r = await api<{ created_count: number; linked_count: number; error_count: number }>("/api/imports", { method: "POST", body: fd });
          message.info(`CSV 导入：新增 ${r.created_count}，关联 ${r.linked_count}，错误 ${r.error_count}。可继续完善名单。`);
        } else message.success("空名单已创建，可追加商户或导入 CSV");
        loadLeads(key); loadBatches();
      }
    } catch (e) { err(e as Error); loadBatches(); } finally { setCreating(false); }
  };

  const openDelete = () => {
    if (!batchKey) return;
    setDelConfirm("");
    setDelPreview(null);
    setDelOpen(true);
    api<DeletePreview>(`/api/batches/${encodeURIComponent(batchKey)}/delete-preview`).then(setDelPreview).catch(err);
  };
  const doDelete = () => {
    if (!batchKey || delConfirm !== batchKey) return;
    setDelBusy(true);
    api<DeletePreview>(`/api/batches/${encodeURIComponent(batchKey)}?confirm=${encodeURIComponent(batchKey)}`, { method: "DELETE" })
      .then((r) => {
        message.success(`已删除批次 ${r.batch_key}：删除门店 ${r.leads_deleted} 家，保留 ${r.leads_kept_other_batches + r.leads_kept_suppressed} 家`);
        setDelOpen(false);
        return api<Batch[]>("/api/batches").then((b) => { setBatches(b); selectBatch(); });
      })
      .catch(err)
      .finally(() => setDelBusy(false));
  };

  const isBackfill = workflow?.params.phase === "email_backfill";
  const contactStage = isBackfill ? "email_backfill" : "contacts";
  const contactResult = workflow?.results[workflow.steps.indexOf(contactStage)];
  const contactRunId = contactResult?.run_id;
  const contactRunKey = `${batchKey || ""}:${workflow?.id || ""}:${String(contactRunId || "")}`;
  const contactRun = loadedRun?.key === contactRunKey ? loadedRun : null;
  const addedStores = isBackfill ? contactRun?.jobs.filter(job => (job.contact_result?.recorded ?? 0) > 0) : undefined;
  const stepResult = contactRun && (!isBackfill || workflow?.status !== "completed")
    ? { ...contactResult, totals: contactRun.totals }
    : contactResult;
  const emailTotals = isBackfill ? stepResult?.totals as Record<string, number> | undefined : undefined;
  const backfillGaps = !!(emailTotals?.failed || emailTotals?.read_partial || emailTotals?.read_failed);
  const loadedContactRunKey = useRef("");
  useEffect(() => afterCommit(() => {
    let current = true;
    if (loadedContactRunKey.current !== contactRunKey) {
      loadedContactRunKey.current = contactRunKey;
      setContactRun(null); setContactError(undefined);
    }
    if (buildOpen && mode === "progress" && contactRunId) api<Omit<NonNullable<typeof contactRun>, "key">>(`/api/runs/${contactRunId}`).then((value) => {
      if (current) { setContactRun({ ...value, key: contactRunKey }); setContactError(undefined); }
    }).catch((e) => { if (current) setContactError(e.message); });
    return () => { current = false; };
  }), [buildOpen, mode, workflow, contactRunId, contactRunKey]);
  const filtered = useMemo(() => pageData ? leads : leads.filter((l) => (missing !== "email" || !l.list_summary?.channels?.includes("email")) && (me?.role !== "member" ? (ownerView !== "mine" || l.assigned_to === me?.username) && (ownerView !== "unassigned" || !l.assigned_to) && (ownerView !== "returned" || (!l.assigned_to && !!l.assignment_return)) && (!ownerFilter || l.assigned_to === ownerFilter) : true) && (!businessType || l.business_type_id === businessType) && (!screen || l.screening_class === screen) && (!q || l.name.toLowerCase().includes(q.toLowerCase()) || (l.postcode ?? "").toLowerCase().includes(q.toLowerCase()))), [leads, pageData, missing, businessType, screen, q, me?.role, me?.username, ownerView, ownerFilter]);
  const matching = pageData?.matching_ids || filtered.map(l=>l.id);
  const stats = pageData?.stats ?? ({ total: leads.length, website: leads.filter((l) => l.website?.trim()).length, candidate: leads.filter((l) => l.screening_class === "candidate").length, unchecked: leads.filter((l) => l.screening_class === "unchecked").length });
  const contactStats = pageData?.contact_stats;
  const restored = useRef(false);
  useEffect(() => {
    if (!loaded || restored.current) return;
    restored.current = true;
    try {
      const saved = JSON.parse(sessionStorage.getItem("beacon-lead-return") || "null");
      sessionStorage.removeItem("beacon-lead-return");
      if (saved?.user === me?.id && saved?.path === returnTo && Number.isFinite(saved?.top)) {
        window.scrollTo(0,saved.top);
      }
    } catch { /* 滚动位置不影响资料读取 */ }
  }, [loaded,returnTo,me?.id]);
  const currentScope = makeScope(validSelection, matching, pageData?.all_ids || leads.map(l=>l.id));
  const stale = selectedRows.length !== validSelection.length;
  const actionsDisabled = storedSelection?.key !== selectionKey || !loaded || !!listError || stale || !!busy || !canWrite;
  const actionIds = scope && !actionsDisabled ? fixedRange(scope, choice, currentScope) : [];
  const drawerRow = filtered.find(r => r.id === contactId);
  const openScope = (action: "export" | "prepare" | EnrichPhase) => {
    setScope(currentScope); setChoice(validSelection.length ? "selected" : undefined);
    if (action === "prepare" || action === "export") setOperation(action);
    else { setEnrichPhase(action); setMode("enrich"); setBuildOpen(true); }
  };
  const rangePicker = scope && <>
    <SalesScopePicker scope={scope} value={choice} disabled={creating || exporting} batch={!!batchKey && !subset}
      onChange={setChoice} />
    {choice && !actionIds.length && <Alert type="warning" message="范围已变化或超出上限，请关闭后重新选择。" />}
  </>;
  const runOperation = async () => {
    if (!actionIds.length) return;
    if (operation === "prepare") {
      setPrepareLeadIds(actionIds); setOperation(undefined); setPrepareOpen(true);
      return;
    }
    setExporting(true);
    try {
      const csv = await api<string>("/api/leads/contacts.csv",json({lead_ids:actionIds}));
      const url = URL.createObjectURL(new Blob(["\ufeff",csv],{type:"text/csv;charset=utf-8"}));
      const a = document.createElement("a");
      a.href=url; a.download="销售联系方式.csv"; a.click();
      setTimeout(()=>URL.revokeObjectURL(url), 1000);
      setOperation(undefined);
    } catch(e) {err(e as Error);} finally {setExporting(false);}
  };
  const goToLead = (r: Lead, section?: string) => "/leads/"+r.id+"?"+new URLSearchParams({returnTo,...(section && {section})});
  const activeFilters = [channel,follow,...Object.values(touch),contact,businessType,missing,screen,ownerView!=="all",ownerFilter].filter(Boolean).length;
  const renderStore = (r: Lead) => <div><Link href={`/leads/${r.id}?returnTo=${encodeURIComponent(returnTo)}`} style={{ fontWeight: 600 }}>{r.name}</Link><div style={{ marginTop: 4, fontSize: 12, color: "#888" }}>{r.postcode || "邮编未登记"}{r.operating_type?.category && r.operating_type.category !== "unknown" && <Tag style={{ marginLeft: 8 }}>{({ restaurant: "餐厅", cafe: "咖啡馆", takeaway: "外卖店", pub: "Pub／酒吧", institution: "机构餐饮" } as Record<string, string>)[r.operating_type.category] || r.operating_type.category}</Tag>}{r.inspection_pending && <Tag color="gold">待首次检查</Tag>}{r.website && /^https?:\/\//i.test(r.website) && <a href={r.website} target="_blank" rel="noreferrer" title={r.website} style={{ marginLeft: 8 }}>网站</a>}</div></div>;
  const renderContacts = (r: Lead) => <ContactCell row={r} channel={channel} query={q} detail={goToLead(r,"contacts")} open={()=>setContactId(r.id)} />;
  const renderOwner = (r: Lead) => r.assignment_return && !r.assigned_to ? <Tag color="orange" title={`${r.assignment_return.returned_by} · ${r.assignment_return.category}：${r.assignment_return.reason}`}>待重新分配</Tag> : <UserIdentity username={r.assigned_to} />;
  const historyHref = (r: Lead) => {
    const progress = r.communication_progress;
    const contact = progress?.status === "replied" && progress.contact_id === null ? "unlinked" : progress?.contact_id;
    return taskLink({lead:r.id, task:progress?.task_id, contact, batch:batchKey, returnTo});
  };
  const renderProgress = (r: Lead) =>
    <LeadProgressCell progress={r.communication_progress} historyHref={historyHref(r)} />;
  const renderNext = (r: Lead) => {
    const action=leadNextAction(r);
    const days = r.communication_progress?.unanswered_days;
    return <div className="sales-next">
      {r.communication_progress?.status === "follow_due" && days != null && days > 0 &&
        <span className="sales-muted">{days} 天未回复</span>}
      {action.target==="tasks" ? <Link href={historyHref(r)} title={leadPriority(r).reason}>{action.text}</Link> :
        r.list_summary?.contacts?.length ? <Button type="link" size="small" onClick={()=>setContactId(r.id)}>
          {canWrite && r.list_summary.contacts.some(c=>c.selectable) ? "选择联系方式":"查看记录"}</Button>
        : <Link href={goToLead(r,"contacts")}>{r.contact_count ? "查看联系方式" : action.text}</Link>}
      <Link href={goToLead(r)} title={"最近更新 "+displayTime(r.list_summary?.updated_at || r.updated_at)}>查看详情</Link>
    </div>;
  };
  const run = (name: string, p: Promise<unknown>, done: (r: never) => string) => { setBusy(name); p.then((r) => { message.success(done(r as never)); loadLeads(batchKey); loadBatches(); }).catch(err).finally(() => setBusy(null)); };

  return (
    <div className="lead-list" onClickCapture={event=>{
      const link = (event.target as Element).closest("a");
      if (link?.pathname.startsWith("/leads/") || link?.pathname==="/tasks") {
        try { sessionStorage.setItem("beacon-lead-return",JSON.stringify({user:me?.id,path:returnTo,top:window.scrollY})); }
        catch { /* 浏览器禁用存储时仍可正常跳转 */ }
      }
    }}>
      <div className="sales-header">
        <HeroBand
          kicker={me?.role === "member" ? "MY STORES" : "LEADS"}
          title={me?.role === "member" ? "我的门店" : "销售线索"}
          subtitle={batchKey ? "销售名单 · " + (currentBatch?.region || batchKey) :
            me?.role === "member" ? "跨名单查看分配给我的门店和客户跟进进度。" : "跨名单查看门店、联系方式和跟进进度，同一家门店只显示一次。"}
          extra={<div className="sales-tools sales-primary">
            {canWrite && <Button icon={<PlusOutlined aria-hidden />} onClick={()=>setManualOpen(true)}>新增门店</Button>}
            <Button aria-expanded={more} onClick={()=>setMore(!more)}>更多操作 <DownOutlined /></Button>
            {canManage && <Button type="primary" href={batchKey ? "/directory?"+new URLSearchParams({batch:batchKey}) : "/directory"}>
              {batchKey ? "从门店池追加" : "从门店池选店"}</Button>}
          </div>}
        />
        <div className="sales-tools sales-scope-bar">
          <div className="sales-tools sales-scope-choice">
            <Select showSearch optionFilterProp="label" aria-label="选择名单" value={batchKey || ""} disabled={creating || !!busy}
              onChange={k=>selectBatch(k||undefined)} className="sales-batch"
              options={[{value:"",label:me?.role==="member" ? "我的全部门店" : "全部门店 · 跨名单"},...batches.map(b=>({
                value:b.batch_key,label:b.batch_key+"（"+(b.candidate_count ?? "—")+" 家）"}))]} />
            {me && <SalesViews key={me.id} user={me.id} current={locationParams.toString()} apply={applyView} subset={subset} />}
          </div>
          <div className="sales-tools">
            <Button href={taskLink({batch:batchKey,returnTo})}>查看沟通进展</Button>
            <Button icon={<ReloadOutlined aria-hidden />} onClick={()=>loadLeads(batchKey)} disabled={!!subset && !subsetIds}>刷新</Button>
          </div>
        </div>
        {more && <div className="sales-tools sales-admin">
          {canWrite && <Button disabled={actionsDisabled || (!validSelection.length && !matching.length)} onClick={()=>openScope("export")}>导出联系方式</Button>}
          {canManage && <>
            <Button disabled={!mounted || locked} onClick={()=>{setCsvFile(null);setCreateMethod("auto");setNewOpen(true);loadAuthorities();}}>建立名单</Button>
            {batchKey && !subset && <>
              <Button disabled={locked} onClick={() => { setMode("append"); setBuildOpen(true); }}>追加商户</Button>
          <Button disabled={locked || !batchKey || !!busy || workflowBlocksActions(workflow)} onClick={async () => { if (!batchKey || !confirm("将重新预筛整份名单 "+stats.total+" 家，保留人工判断。继续吗？")) return; try { await api(`/api/batches/${encodeURIComponent(batchKey)}/screen`, json({})); message.success("已按当前策略重新预筛，人工判断保留"); await loadLeads(batchKey); } catch (e) { message.error((e as Error).message); } }}>重新预筛</Button>
          {me?.role === "admin" && <Button href="/settings?section=screen" icon={<SettingOutlined aria-hidden />}>配置筛选策略</Button>}
          <Upload disabled={!batchKey || locked} accept=".csv" showUploadList={false} customRequest={({ file }) => { if (!batchKey) return message.warning("先选择批次"); const fd = new FormData(); fd.append("batch_key", batchKey); fd.append("file", file as File); run("csv", api("/api/imports", { method: "POST", body: fd }), (r: { created_count: number; linked_count: number; skipped_count: number; error_count: number }) => `导入：新增 ${r.created_count}，关联 ${r.linked_count}，跳过 ${r.skipped_count}，错误 ${r.error_count}`); }}>
            <Button disabled={!batchKey || locked}>追加 CSV</Button>
          </Upload>
          <Button disabled={!batchKey || locked} loading={busy === "run"} onClick={() => confirm("将为整份名单 "+stats.total+" 家启动菜单获取与分析，可能产生模型费用。继续吗？") && run("run", api(`/api/batches/${encodeURIComponent(batchKey!)}/runs`, json({ steps: ["fetch", "analyze"] })), (r: { status: string; totals: Record<string, number> }) => `批量运行 ${label(r.status)}：${JSON.stringify(r.totals)}`)}>批量抓取 + 分析</Button>
          <Button href={batchKey ? `/api/batches/${encodeURIComponent(batchKey)}/export.csv` : undefined} disabled={!batchKey}>导出 CSV</Button>

              <Button danger disabled={locked} onClick={openDelete}>删除批次</Button>
            </>}
          </>}
          <Button onClick={()=>setOrder({key:"updated_at",desc:true})}>按最近更新排序</Button>
        </div>}
        {subset && mounted && <Alert style={{marginTop:12}} showIcon type={subsetIds?"info":"warning"}
          message={subsetIds ? "仅查看从门店池选中的范围 · "+subsetIds.length+" 家，按当前名单和权限取交集" : "选店范围已失效，请回门店池重新选择。"}
          action={<Button size="small" onClick={()=>selectBatch(batchKey)}>查看整份名单</Button>} />}
      </div>
      {canManage && batchKey && <EnrichmentHistory batchKey={batchKey} refreshKey={workflow?.id+":"+workflow?.status} />}
      {workflowLoadError && <Alert type="warning" message="任务进度读取失败" action={<Button onClick={()=>batchKey && loadWorkflow(batchKey).catch(err)}>重试</Button>} />}
      {workflowUnfinished(workflow) && <Alert showIcon type={workflow?.status === "failed" ? "warning" : "info"} style={{ marginBottom: 16 }} message={workflow?.status === "failed" ? "部分补充数据未完成，名单可以继续使用" : "这份名单有任务等待继续或正在处理"} description={workflow?.status === "failed" ? "已取得的数据保留；可重试失败项，也可追加商户、完善名单或处理现有线索。" : "任务参数与进度已保存，继续时从未完成步骤接续。"} action={<Button disabled={!!busy || creating} onClick={() => { setMode("progress"); setBuildOpen(true); }}>查看 / 继续任务</Button>} />}

      <div className="sales-counters" role="group" aria-label="按联系方式筛选门店">
        {CONTACT_VIEWS.map(({ value, label }) => {
          const key = (value || "total") as keyof ContactStats;
          const count = contactStats?.[key] ?? (!value && loaded ? matching.length : undefined);
          return <StatCard key={key} {...metricStyles[key]} title={label} value={count ?? "—"} pressed={value === contact}
            onClick={() => { setContact(value); setListPage(1); }} />;
        })}
      </div>
      <Card size="small" className="lead-list-panel">
        <div className="sales-heading lead-list-selection">
          <div className="sales-inline">
            <strong className="sales-table-title">门店列表</strong>
            <span aria-live="polite">筛选结果 {loaded ? matching.length : "—"} 家 · 已勾选 {validSelection.length} 家</span>
            {!!currentScope.outside && <span className="sales-warning">含筛选外 {currentScope.outside} 家</span>}
            {stale && loaded && <span className="sales-warning">部分勾选已失效，请清除后重新选择</span>}
            {!!selectedRows.length && <Button size="small" type="link" onClick={()=>selectRows([])}>清除勾选</Button>}
          </div>
          <div className="sales-tools">
            {canManage && !batchKey && <span className="sales-muted">选择一份名单后可批量查找联系方式或补查邮箱</span>}
            <LeadAssignment leadIds={actionsDisabled ? [] : validSelection} filteredLeadIds={actionsDisabled ? [] : matching}
              onChanged={() => { loadLeads(batchKey); loadBatches(); selectRows([]); }} />
            {canManage && batchKey && <Button disabled={actionsDisabled || locked || (!matching.length && !validSelection.length)} onClick={()=>openScope("review")}>查找联系方式</Button>}
            {canManage && batchKey && <Button disabled={actionsDisabled || locked || (!matching.length && !validSelection.length)} onClick={()=>openScope("sync")}>完善名单</Button>}
            {canWrite && <Button type="primary" disabled={actionsDisabled || (!matching.length && !validSelection.length)} onClick={()=>openScope("prepare")}>准备触达</Button>}
          </div>
        </div>
        <div className={"lead-list-filters sales-filters" + (expandedFilters ? " sales-advanced" : "")} role="group" aria-label="线索筛选">
          <Input.Search allowClear key={q} defaultValue={q} maxLength={256} placeholder="名称、邮编、邮箱或号码" aria-label="搜索门店或联系方式" onSearch={v=>{setQ(v.trim());setListPage(1);}} onChange={e=>{if(!e.target.value){setQ("");setListPage(1);}}} />
          <Button className="sales-filter-toggle" aria-expanded={expandedFilters} onClick={()=>setExpandedFilters(!expandedFilters)}>
            {expandedFilters ? "收起筛选" : "更多筛选"}{activeFilters > 0 && " · "+activeFilters}
          </Button>
          <Select allowClear aria-label="联系方式渠道" placeholder="联系方式渠道" value={channel} options={channelOptions} onChange={v=>{setChannel(v);setListPage(1);}} />
          <Select allowClear aria-label="跟进状态" placeholder="全部跟进状态" value={follow} onChange={v=>{setFollow(v);setListPage(1);}}
            options={[{value:"uncontacted",label:"未联系"},{value:"needs_attention",label:"待回复或处理"},...Object.entries(PROGRESS).map(([value,label])=>({value,label}))]} />
          <TouchFilterButton value={touch} onChange={applyTouch} />
          <Select allowClear aria-label="查找结果" placeholder="查找结果" value={contact} onChange={v=>{setContact(v);setListPage(1);}}
            options={[...CONTACT_VIEWS.slice(1),...Object.entries(SCAN_STATES).map(([value,label])=>({value,label}))]} />
          <Select allowClear placeholder="FSA 登记类型" aria-label="FSA 登记类型" value={businessType} onChange={(v) => { setBusinessType(v); setListPage(1); }} options={BUSINESS_TYPES} />
          <Select aria-label="资料缺项" allowClear placeholder="筛选资料缺项" value={missing} onChange={v=>{setMissing(v);setListPage(1);}} options={[
            {value:"website",label:"缺官网"},{value:"contacts",label:"缺联系方式"},{value:"email",label:"缺邮箱"},{value:"menu",label:"缺菜单"},{value:"analysis",label:"有菜单待分析"},{value:"failed",label:"资料处理失败"}
          ]} />
          <Select allowClear placeholder="筛选分类" aria-label="筛选分类" value={screen} onChange={(v) => { setScreen(v); setListPage(1); }} options={SCREENING.map((s) => ({ value: s, label: SCREEN_ZH[s] ?? s }))} />
          <Select className={me?.role === "member" ? "sales-wide-filter" : undefined} aria-label="门店归属视图" value={me?.role === "member" ? "mine" : ownerView} disabled={me?.role === "member"} onChange={(v) => { setOwnerView(v); setListPage(1); }} options={[{ value: "all", label: "全部门店" }, { value: "mine", label: "我的门店" }, { value: "unassigned", label: "未分配" }, { value: "returned", label: "待重新分配" }]} />
          {me?.role !== "member" && <Select aria-label="门店负责人筛选" allowClear placeholder="筛选已有负责人" value={ownerFilter} onChange={(v) => { setOwnerFilter(v); setListPage(1); }} notFoundContent="当前名单尚无已分配负责人，请点击“分配门店”" options={(pageData?.owners || [...new Set(leads.map((l) => l.assigned_to).filter((v): v is string => !!v))]).map((v) => ({ value: v, label: v }))} />}

          <Button onClick={()=>applyView(new URLSearchParams({...batchKey && {batch:batchKey},...subset && {subset}}))}>重置筛选</Button>
        </div>
        <TouchFilterTags value={touch} onChange={applyTouch} />
        {listError && <Alert showIcon type="error" message={listError} action={<Button onClick={()=>loadLeads(batchKey)}>重试</Button>} />}
        <Table<Lead> locale={{emptyText:subset && !subsetIds ? "未加载选店范围" : "此范围暂无门店"}} loading={!loaded && !listError && (!subset || !!subsetIds)} onChange={(_,__,sorter,extra)=>{
          if(extra.action!=="sort" || Array.isArray(sorter)) return;
          setOrder(sorter.order ? {key:String(sorter.columnKey || sorter.field),desc:sorter.order==="descend"} : {key:"updated_at",desc:true}); setListPage(1);
        }} scroll={compact ? undefined : {x:canManage ? 1000 : 895}} tableLayout={compact ? "fixed" : undefined} rowSelection={canWrite ? { selectedRowKeys: selectedRows, onChange: selectRows, preserveSelectedRowKeys: true } : undefined} rowKey="id" size="small" dataSource={filtered} pagination={{ current: listPage, pageSize, total:matching.length, onChange: (p, size) => { setListPage(p); setPageSize(size); }, showSizeChanger: true, showTotal: (t) => `共 ${t} 条` }}
          expandable={compact ? undefined : { expandedRowRender: (r) => <Space align="start" size={32} wrap><LeadCompleteness id={r.id} summary={r.list_summary} returnTo={returnTo} /><div><div>来源：{r.source_key}</div><div>FSA 登记类型：{businessLabel(r.business_type_id, r.business_type_name)}</div><div>网站：{r.website ? <a href={r.website} target="_blank" rel="noreferrer">{r.website}</a> : "未登记"}</div><ScreenTag value={r.screening_class} reason={r.screening_reason} /></div><WebsiteReview lead={r} onChanged={() => loadLeads(batchKey)} /></Space> }}
          columns={compact ? [{
            title: "门店与联系方式",
            render: (_,r) => <div className="sales-compact">
              {renderStore(r)}
              {renderContacts(r)}
              <div className="sales-inline">{canManage && renderOwner(r)}{renderProgress(r)}</div>
              {renderNext(r)}
            </div>
          }] : [
            { title: "门店", dataIndex: "name", width: 194, fixed: screens.lg ? "left" : undefined, render: (_,r) => renderStore(r), key:"name", sortOrder:order.key==="name" ? order.desc ? "descend":"ascend":null, sorter:pageData ? true : (a, b) => a.name.localeCompare(b.name) },
            { title: "联系方式", width: 288, render: (_,r) => renderContacts(r) },
            ...(["admin", "director"].includes(me?.role || "") ? [{ title: "负责人", width: 105, render: (_: unknown, r: Lead) => renderOwner(r) }] : []),
            { title: "跟进状态", width: 185, key: "follow_up", sortOrder:order.key==="follow_up" ? order.desc ? "descend":"ascend":null,
              sorter:pageData ? true : (a,b)=>leadPriority(a).rank-leadPriority(b).rank,
              sortDirections:["ascend","descend"],showSorterTooltip:{title:"按回复、执行异常和跟进优先级排序"},
              render: (_,r) => renderProgress(r)},
            { title: "下一步", width: 142, render: (_,r) => renderNext(r)},
          ]} />
      </Card>

      {drawerRow && <ContactDrawer key={drawerRow.id} row={drawerRow} rows={filtered} returnTo={returnTo} canWrite={canWrite}
        refresh={()=>loadLeads(batchKey)} onChange={id=>{setContactId(id);if(!id)void loadLeads(batchKey);}} />}
      <Modal title={operation==="export"?"导出联系方式":"准备触达"} open={!!operation} onCancel={()=>!exporting && setOperation(undefined)}
        confirmLoading={exporting} okButtonProps={{disabled:!actionIds.length}} onOk={runOperation} cancelText="取消"
        okText={(operation==="export"?"导出":"继续准备")+(actionIds.length ? " "+actionIds.length+" 家":"")}>
        {rangePicker}
        {operation==="export" ? "每条已保存的联系方式单独一行，包含状态和来源，请妥善保管。" : "下一步选择渠道并准备消息，不会自动发送。"}
      </Modal>
      <PrepareOutreach open={prepareOpen} leadIds={prepareLeadIds || (validSelection.length ? validSelection : matching)} batchKey={batchKey} returnTo={returnTo} onClose={() => { setPrepareOpen(false); loadLeads(batchKey); }} onChanged={() => loadLeads(batchKey)} />
      <ManualLead open={manualOpen} onClose={() => setManualOpen(false)} batches={batches} batchKey={batchKey} onSaved={() => { loadBatches(); loadLeads(batchKey); }} />
      <Modal title="建立名单" forceRender={mounted} open={newOpen} onCancel={() => { if (!creating) setNewOpen(false); }} footer={null} destroyOnHidden maskClosable={false} closable={!creating}>
          <Form name="create-list" form={createForm} layout="vertical" initialValues={{ exclude_awaiting: false, business_type_ids: [1] }} onFinish={createBatch} onValuesChange={(changed, values) => {
            if ("region" in changed && (!values.batch_key || values.batch_key === generatedName.current)) {
              generatedName.current = listName(values.region);
              createForm.setFieldValue("batch_key", generatedName.current);
            }
          }}>
            {createMethod === "auto" && !authorities.length && !authFailed && <Alert type="info" showIcon message="还没有已同步的门店池" description={<Link href="/directory">前往门店池，选择地区并同步后即可建立名单</Link>} style={{ marginBottom: 16 }} />}
            <Form.Item label="创建方式"><Radio.Group value={createMethod} onChange={(e) => setCreateMethod(e.target.value)} options={[{ value: "auto", label: "自动获取" }, { value: "csv", label: "导入 CSV" }, { value: "empty", label: "仅建空名单" }]} /></Form.Item>
            {authFailed && createMethod === "auto" && <Alert type="warning" showIcon message="门店池暂不可用" description="可以重试读取，或选择导入 CSV。" action={<Button size="small" onClick={loadAuthorities}>重试加载</Button>} style={{ marginBottom: 12 }} />}
            <Form.Item name="region" label="地区" extra={createMethod === "auto" ? "从已经同步的门店池选入所选类型全部商户，不会在这里请求 FSA。" : undefined} rules={[{ required: createMethod === "auto", message: "请选择地区" }]}>
              {authFailed && createMethod !== "auto" ? <Input placeholder="可选，例如 Camden" /> : <Select showSearch allowClear placeholder={createMethod === "auto" ? "搜索英国地区，例如 Camden" : "可选，选择名单所属地区"} optionFilterProp="label" loading={authoritiesLoading} options={authorities.map((a) => ({ value: a.name, label: `${a.name}${a.region ? `（${a.region}）` : ""} · 门店池 ${a.pool_count} 家 · ${a.last_success_at ? new Date(a.last_success_at).toLocaleDateString("zh-CN") : "未同步"}` }))} />}
            </Form.Item>
            {createMethod === "auto" && <Alert type="info" showIcon message="从门店池选入所选类型的全部商户" description={`名单成员固定。${SOURCE_SYNC_DESCRIPTION}可在建好名单后进一步查找官网联系方式。`} style={{ marginBottom: 16 }} />}
            {createMethod === "auto" && <Form.Item name="business_type_ids" label="商户类型" rules={[{ required: true, type: "array", min: 1, message: "请至少选择一种商户类型" }]} extra="默认餐厅类；其他类型按需选入。Pub 类包含夜店，是否有菜单需进一步核实。"><Select mode="multiple" options={BUSINESS_TYPES} /></Form.Item>}
            <Form.Item name="batch_key" label="名单名称" rules={[{ max: 64, message: "最多 64 个字符" }, { validator: (_, value) => value && !value.trim() ? Promise.reject(new Error("名称不能只有空格")) : Promise.resolve() }]} extra="根据地区自动生成，可修改；留空也会自动生成。"><Input maxLength={64} placeholder="选择地区后自动生成" /></Form.Item>
            {createMethod === "csv" && <Form.Item label="CSV 文件" required extra="至少包含 name，以及 source_key、source_id 或 fhrsid 中的一项。">
              <Upload accept=".csv" fileList={csvFile ? [{ uid: "selected", name: csvFile.name, status: "done" }] : []} maxCount={1} beforeUpload={(file) => { setCsvFile(file); return false; }} onRemove={() => { setCsvFile(null); }}><Button>选择 CSV 文件</Button></Upload>
            </Form.Item>}
            <Collapse ghost items={[{ key: "advanced", label: "高级选项", children: <>
              {createMethod === "auto" && <Form.Item name="exclude_awaiting" label="排除尚未首次检查的商家" valuePropName="checked" extra="默认保留。待检查不等于不适合联系，也不代表已确认新开业。"><Switch /></Form.Item>}
              <Form.Item name="notes" label="备注"><Input.TextArea rows={2} /></Form.Item>
            </> }]} />
            <Button type="primary" htmlType="submit" block loading={creating} disabled={createMethod === "auto" && (authFailed || !authorities.length)}>{createMethod === "auto" ? "创建并开始获取" : createMethod === "csv" ? "创建并导入" : "创建空名单"}</Button>
          </Form>
      </Modal>

      <Modal title={`删除批次 · ${batchKey ?? ""}`} open={delOpen} onCancel={() => setDelOpen(false)} okText="永久删除" okButtonProps={{ danger: true, disabled: !delPreview || !!delPreview.unresolved_deliveries || delConfirm !== batchKey, loading: delBusy }} onOk={doDelete} cancelText="取消" destroyOnHidden>
        {!delPreview ? <p>正在统计影响范围…</p> : (
          <>
            {!!delPreview.unresolved_deliveries && <Alert type="warning" showIcon message={`有 ${delPreview.unresolved_deliveries} 条发送中或结果未知的记录，请先在客户沟通核对。`} />}
            <Alert type="error" showIcon style={{ marginBottom: 12 }} message="删除后不可恢复" description={`将删除 ${delPreview.leads_deleted} 家只属于本批次的门店，连同它们的菜单文件、分析、样稿文案、联系方式、任务和回复记录。`} />
            <Descriptions size="small" column={2} bordered style={{ marginBottom: 12 }} items={[
              { key: "a", label: "批次内门店", children: delPreview.leads_in_batch },
              { key: "b", label: "将删除门店", children: delPreview.leads_deleted },
              { key: "c", label: "保留（属于其他批次）", children: delPreview.leads_kept_other_batches },
              { key: "d", label: "保留（有拒收 / 退订记录）", children: delPreview.leads_kept_suppressed },
              { key: "e", label: "菜单文件", children: delPreview.menu_assets },
              { key: "f", label: "分析版本", children: delPreview.analyses },
              { key: "g", label: "样稿 / 文案", children: delPreview.content_pieces },
              { key: "h", label: "联系方式与核验记录", children: delPreview.contacts },
              { key: "i", label: "任务（其中已发送）", children: `${delPreview.tasks}（${delPreview.tasks_sent}）` },
              { key: "j", label: "回复 / 事件", children: delPreview.events },
              { key: "k", label: "导入与运行记录", children: delPreview.import_runs + delPreview.batch_runs },
              { key: "l", label: "成本记录", children: delPreview.cost_entries },
            ]} />
            {delPreview.tasks_sent > 0 && <Alert type="warning" showIcon style={{ marginBottom: 12 }} message={`有 ${delPreview.tasks_sent} 个任务已发送，真实联系记录会一并删除`} />}
            {delPreview.leads_kept_suppressed > 0 && <Alert type="info" showIcon style={{ marginBottom: 12 }} message="有拒收 / 退订记录的门店不会删除，以保证抑制继续生效；它们会脱离本批次" />}
            <p style={{ marginBottom: 6 }}>输入批次键 <b>{batchKey}</b> 以确认：</p>
            <Input value={delConfirm} onChange={(e) => setDelConfirm(e.target.value)} placeholder={batchKey} />
          </>
        )}
      </Modal>

      {mounted && <Drawer forceRender title={`${mode === "append" ? "追加商户" : mode === "enrich" ? "完善名单" : "名单任务"} · ${batchKey ?? ""}`} open={buildOpen} onClose={() => setBuildOpen(false)} width={520}>
        {mode === "progress" ? workflow ? <>
          <p>目标名单：<b>{batchKey}</b> · {workflow.params.lead_ids?.length ? `指定范围 ${workflow.params.lead_ids.length} 家` : workflow.kind === "enrich" ? "完善现有门店" : workflow.kind === "append" ? "追加商户" : "建立名单"}</p>
          {workflow.params.authority_name && <p>地区：{workflow.params.authority_name} · 本次数量：{workflow.params.sample_n ?? "全部"}<br />类型：{workflow.params.business_type_ids?.map((id) => businessLabel(id)).join(" / ")}</p>}
          <Typography.Paragraph type="secondary">{isBackfill ? "仅从已有官网来源补查邮箱，不调用 AI 或 Google，不发信。" : usageLabel(workflow.params.ai_usage)}{etaLabel(workflow) && <><br />{etaLabel(workflow)}</>}</Typography.Paragraph>
          <Steps direction="vertical" size="small" current={workflow.step} status={workflow.status === "failed" ? "error" : workflow.status === "completed" ? "finish" : "process"} items={workflow.steps.map((stage, i) => ({ title: WORKFLOW_TITLES[stage], description: workflowSummary(stage, stage === contactStage ? stepResult : workflow.results[i]) }))} />
          {isBackfill && <Typography.Paragraph type="secondary">范围内不符合条件的门店不安排扫描。扫描前会再检查一次，已补齐邮箱或已拒收的门店计入执行时跳过。</Typography.Paragraph>}
          {contactError && <Alert type="warning" message={`${isBackfill ? "门店明细" : "读取失败明细"}暂不可用：${contactError}`} />}
          {!!addedStores?.length && <Collapse style={{ marginTop: 12 }} items={[{
            key: "new-emails", label: `查看新增邮箱的门店（${addedStores.length} 家）`,
            children: <Table rowKey="id" size="small" pagination={{ pageSize: 5 }} dataSource={addedStores} columns={[
              { title: "门店", render: (_, j) => <Link href={`/leads/${j.lead_id}?section=contacts&returnTo=${encodeURIComponent(returnTo)}`}>
                {leads.find(l => l.id === j.lead_id)?.name || `查看门店 · ${j.lead_id.slice(0, 8)}`}
              </Link> },
              { title: "新增邮箱", width: 96, render: (_, j) => `${j.contact_result?.recorded} 个` },
            ]} />,
          }]} />}
          {workflow.steps.includes("contacts") && <Typography.Paragraph type="secondary">联系方式汇总自网站、Overture 和 Google Places。各渠道按门店计数，同一家可计入多类；网站读取失败不影响已有联系方式使用，重试保留成功结果。</Typography.Paragraph>}
          {contactRun?.jobs.some((j) => j.step === "contacts" && j.status === "failed") && <Collapse style={{ marginTop: 12 }} items={[{ key: "contact-errors", label: "查看未完成门店与具体原因", children: <Table rowKey="id" size="small" pagination={{ pageSize: 5 }} dataSource={contactRun.jobs.filter((j) => j.step === "contacts" && j.status === "failed")} columns={[
            { title: "门店", render: (_, j) => <Link href={`/leads/${j.lead_id}`}>{leads.find((l) => l.id === j.lead_id)?.name || j.lead_id}</Link> },
            { title: "失败原因", render: (_, j) => <><div>{contactFailureLabel(j.contact_result?.page_errors?.map((p) => p.error).join("；") || j.error || "")}</div><details><summary>原始记录</summary>{j.contact_result?.page_errors?.length ? j.contact_result.page_errors.map((p, i) => <p key={i} style={{ overflowWrap: "anywhere" }}>{p.url}<br />{p.error}</p>) : <p>{j.error}；历史任务未保存逐页错误时，需重试确认。</p>}</details></> },
          ]} /> }]} />}
          {workflow.error && <Alert type="warning" showIcon message="部分数据未补齐，不影响名单使用" description={workflow.error.replace(/^ValueError:\s*/, "")} style={{ margin: "16px 0" }} />}
          {workflow.status === "completed" ? <Alert type={backfillGaps ? "warning" : "success"} showIcon
            message={isBackfill ? backfillGaps ? "邮箱补查结束，部分门店未读完" : "邮箱补查完成" : "处理完成"}
            description={isBackfill
              ? "可选择新邮箱准备邮件，也可再次补查仍未保存邮箱的门店。"
              : workflow.params.phase === "sync" ? `已记录的联系方式可直接在门店列表查看。${WEBSITE_LOOKUP_HINT}` : "选择联系方式即可准备触达。发送前请预览并确认收件人和消息内容。"}
            style={{ marginTop: 16 }} /> : workflow.status === "cancelled" ? <Alert type="info" message="任务已结束，已有结果保留" /> : <>
            <p style={{ color: "#6b7280" }}>{workflow.status === "failed" ? "本次补充已停止。关闭面板即可继续操作名单；重试只处理未完成项。" : "任务由后台执行，关闭页面不影响处理。服务重启后从检查点恢复；已完成步骤不重做。"}</p>
            <Space>
              <Button type="primary" loading={creating} disabled={!canWrite || creating || !!busy || (!!workflow.params.background && ["pending", "running"].includes(workflow.status))} onClick={() => executeWorkflow(batchKey!, workflow)}>{workflow.status === "failed" ? "重试未完成步骤" : "继续任务"}</Button>
              <Button disabled={!canWrite || cancelling} onClick={cancelWorkflow}>结束任务</Button>
            </Space>
          </>}
        </> : <p>正在读取任务进度…</p> : mode === "enrich" ? <>
          <Radio.Group aria-label="完善方式" value={enrichPhase} disabled={creating} onChange={e => setEnrichPhase(e.target.value)} style={{ marginBottom: 16 }} options={[{ value: "sync", label: "同步来源资料" }, { value: "review", label: "筛选与联系方式" }, { value: "email_backfill", label: WORKFLOW_TITLES.email_backfill }]} />
          {rangePicker}
          {enrichPhase === "email_backfill" ? <Alert type="info" showIcon message="只查缺失邮箱"
            description="只扫描未排除、未拒收、缺邮箱且有独立官网来源的门店。已有资料保留，不调用 Google 或 AI，不发送邮件。" /> :
            <Alert type="info" showIcon message={enrichPhase==="sync" ? "同步并记录来源提供的联系方式" : "进一步查找官网联系方式"}
              description={enrichPhase==="sync" ? SOURCE_SYNC_DESCRIPTION + "本次不读取官网页面。" : "保留已记录的联系方式，复用已同步的资料，按策略预筛后读取官网。可能调用 Google 和 AI，不发送消息。"} />}
          <Button type="primary" block disabled={locked || !actionIds.length} loading={creating} style={{marginTop:16}} onClick={()=>startWorkflow("enrich")}>
            {enrichPhase==="sync" ? "开始同步资料" : enrichPhase==="review" ? "开始筛选与联系方式" : "补查缺失邮箱"}
            {actionIds.length ? " · "+actionIds.length+" 家" : ""}
          </Button>
        </> : <>
          <Alert showIcon type="info" message={`追加到 ${currentBatch?.region || "未设置地区"}`} description={`选入所选类型的全部剩余商户，自动排除已有成员。${SOURCE_SYNC_DESCRIPTION}可在追加后进一步查找官网联系方式。`} style={{ marginBottom: 16 }} />
          {authFailed && <Alert type="warning" message="门店池暂不可用" action={<Button size="small" onClick={loadAuthorities}>重试加载</Button>} style={{ marginBottom: 16 }} />}
          {!authFailed && authorities.length > 0 && !appendAuthority && <Alert type="warning" message="该地区尚未同步到门店池，请先前往门店池同步，或追加 CSV" style={{ marginBottom: 16 }} />}
          <Form name="append-list" form={fsaForm} layout="vertical" initialValues={{ business_type_ids: [1], exclude_awaiting: false }} onFinish={(v) => startWorkflow("append", v)}>
            <Form.Item label="地区" htmlFor="append-list-region"><Input id="append-list-region" disabled value={currentBatch?.region ?? "未设置"} /></Form.Item>
            <Form.Item name="business_type_ids" label="商户类型" rules={[{ required: true, type: "array", min: 1, message: "请至少选择一种类型" }]}><Select mode="multiple" options={BUSINESS_TYPES} /></Form.Item>
            <Collapse ghost items={[{ key: "filters", label: "高级筛选", children: <Form.Item name="exclude_awaiting" label="排除尚未首次检查的商家" valuePropName="checked"><Switch /></Form.Item> }]} />
            <Button type="primary" htmlType="submit" block disabled={locked || !appendAuthority} loading={creating}>追加并完善</Button>
          </Form>
        </>}
        <Modal title="结束这个未完成任务？" open={!!cancelTarget} onCancel={() => { if (!cancelling) setCancelTarget(undefined); }} onOk={confirmCancelWorkflow} confirmLoading={cancelling} closable={!cancelling} maskClosable={!cancelling} cancelButtonProps={{ disabled: cancelling }} okText="结束任务" cancelText="返回">
          <p>已加入的门店和已完成的结果会保留。正在进行的请求可能需要收尾，收尾期间请稍候再开始新任务。</p>
          {cancelError && <Alert type="error" showIcon message="未能结束任务" description={cancelError} />}
        </Modal>
      </Drawer>}

    </div>
  );
}

export default function LeadsPage() {
  return <Suspense><LeadsInner /></Suspense>;
}
