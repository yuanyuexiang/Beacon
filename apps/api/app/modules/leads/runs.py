"""D10：批次处理运行。每家/每个文件一个 job，独立状态与尝试次数；一条失败不终止整批；
重启后未完成/失败的 job 可续跑；成功的 job 不重复执行（分析层本身幂等）。"""

import enum
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.models_base import Base, Timestamped, UUIDPk
from app.integrations import ai_runtime
from app.modules.leads import email_backfill
from app.modules.leads.models import Batch, BatchLead, Lead
from app.modules.menus import analysis as rules
from app.modules.menus import service as menu_service
from app.modules.menus.models import AnalysisStatus, FetchStatus, MenuAsset

STALE_AFTER = timedelta(minutes=30)
STEPS = ("fetch", "analyze", "contacts")


class RunStatus(enum.StrEnum):
    running = "running"
    completed = "completed"
    completed_with_failures = "completed_with_failures"


class JobStatus(enum.StrEnum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


def _enum(e: type[enum.StrEnum], name: str) -> Enum:
    return Enum(e, name=name, native_enum=False, length=40, values_callable=lambda x: [i.value for i in x])


class BatchRun(UUIDPk, Timestamped, Base):
    __tablename__ = "batch_run"
    batch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batch.id", ondelete="CASCADE"), nullable=False
    )
    steps: Mapped[list] = mapped_column(JSONB, nullable=False)
    status: Mapped[RunStatus] = mapped_column(_enum(RunStatus, "run_status"), default=RunStatus.running, nullable=False)
    started_by: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totals: Mapped[dict | None] = mapped_column(JSONB)


class BatchJob(UUIDPk, Base):
    __tablename__ = "batch_job"
    __table_args__ = (UniqueConstraint("run_id", "lead_id", "step", "target_id", name="uq_batch_job"),)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batch_run.id", ondelete="CASCADE"), nullable=False
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("lead.id", ondelete="CASCADE"), nullable=False
    )
    step: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # menu_asset.id
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus, "job_status"), default=JobStatus.pending, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    contact_result: Mapped[dict | None] = mapped_column(JSONB)
    result_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # 例如 analysis id
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunError(ValueError):
    pass


def _needs_contact_scan(lead: Lead | None, configured: bool | None = None) -> bool:
    """只排除无可用来源、被规则剔除或已成功读取过当前来源组合的门店。"""
    from app.modules.sales.contact_ranking import VERSION
    from app.modules.sales.contacts import crawl_sources, source_signature

    if lead is None or lead.screening_class.value.startswith("excluded"):
        return False
    raw = lead.raw or {}
    signature = source_signature(lead)
    if not signature:
        return False
    scan = raw.get("contacts_scan")
    if configured is None:
        configured = ai_runtime.available()
    if not scan or scan.get("ranking_version") != VERSION or (configured and scan.get("ai_status") != "completed"):
        return True
    # 旧版成功记录没有来源签名，不能仅因升级重新抓取全部官网。
    if scan.get("source_signature") and scan["source_signature"] != signature:
        return True
    # 只有社媒主页时不抓网页，零页不代表读取失败。有其他官网可回退时仍允许重试。
    return scan.get("website") != lead.website or bool(
        crawl_sources(lead) and (not scan.get("pages_ok") or scan.get("pages_failed"))
    )


def plan_jobs(db: Session, run: BatchRun, batch: Batch, lead_ids: list[str] | None = None) -> int:
    """按批次成员规划 job；已有相同 (lead, step, target) 的不重复创建。返回新增数。"""
    added = 0
    members = select(BatchLead).where(BatchLead.batch_id == batch.id)
    if lead_ids is not None:
        members = members.where(BatchLead.lead_id.in_([uuid.UUID(i) for i in lead_ids]))
    if "contacts" in run.steps:
        from app.modules.sales.models import Suppression, SuppressionScope

        configured = ai_runtime.available()
        stopped = select(Suppression.id).where(
            Suppression.lead_id == Lead.id, Suppression.scope == SuppressionScope.lead
        )
        planned = select(BatchJob.id).where(
            BatchJob.run_id == run.id, BatchJob.step == "contacts", BatchJob.lead_id == Lead.id
        )
        leads = select(Lead).where(
            Lead.id.in_(members.with_only_columns(BatchLead.lead_id)), ~stopped.exists(), ~planned.exists()
        )
        for lead in db.scalars(leads.execution_options(yield_per=100)):
            if _needs_contact_scan(lead, configured):
                db.add(BatchJob(run_id=run.id, lead_id=lead.id, step="contacts", status=JobStatus.pending, attempts=0))
                added += 1
    if not {"fetch", "analyze"}.intersection(run.steps):
        db.commit()
        return added
    existing = {(j.lead_id, j.step, j.target_id) for j in db.scalars(select(BatchJob).where(BatchJob.run_id == run.id))}
    for m in db.scalars(members).all():
        assets = db.scalars(select(MenuAsset).where(MenuAsset.lead_id == m.lead_id)).all()
        for a in assets:
            if "fetch" in run.steps and a.source_url and a.fetch_status != FetchStatus.fetched:
                key = (m.lead_id, "fetch", a.id)
                if key not in existing:
                    db.add(
                        BatchJob(
                            run_id=run.id,
                            lead_id=m.lead_id,
                            step="fetch",
                            target_id=a.id,
                            status=JobStatus.pending,
                            attempts=0,
                        )
                    )
                    existing.add(key)
                    added += 1
            if "analyze" in run.steps and a.fetch_status == FetchStatus.fetched:
                latest = menu_service.latest_analysis(db, a.id)
                if (
                    latest is not None
                    and latest.status != AnalysisStatus.failed
                    and latest.input_sha256 == a.sha256
                    and not (latest.engine == "rules" and latest.engine_version != rules.RULES_VERSION)
                ):
                    continue  # 已有当前规则版本的有效结果（人工修正版本也保留）
                key = (m.lead_id, "analyze", a.id)
                if key not in existing:
                    db.add(
                        BatchJob(
                            run_id=run.id,
                            lead_id=m.lead_id,
                            step="analyze",
                            target_id=a.id,
                            status=JobStatus.pending,
                            attempts=0,
                        )
                    )
                    existing.add(key)
                    added += 1
    db.commit()
    return added


def start_run(db: Session, batch: Batch, steps: list[str], by: str) -> BatchRun:
    bad = [s for s in steps if s not in STEPS]
    if bad or not steps:
        raise RunError(f"不支持的步骤：{bad or '(空)'}；可用：{STEPS}")
    run = BatchRun(
        batch_id=batch.id, steps=steps, status=RunStatus.running, started_by=by, started_at=datetime.now(UTC)
    )
    db.add(run)
    db.flush()
    plan_jobs(db, run, batch)
    return run


def resume_run(db: Session, run: BatchRun) -> int:
    """失败或超时仍为 running 的 job 重置为 pending。返回重置数。"""
    n = 0
    stale_before = datetime.now(UTC) - STALE_AFTER
    for j in db.scalars(select(BatchJob).where(BatchJob.run_id == run.id)).all():
        if j.status == JobStatus.failed or (
            j.status == JobStatus.running and (j.started_at is None or j.started_at < stale_before)
        ):
            j.status, j.error = JobStatus.pending, None
            n += 1
    run.status = RunStatus.running
    run.finished_at = None
    db.commit()
    return n


def execute(
    db: Session, run: BatchRun, max_jobs: int | None = None, should_stop: Callable[[], bool] | None = None
) -> BatchRun:
    """顺序执行 pending job；抓取完成后重新规划一次，使同一轮里新抓到的文件也得到分析。"""
    _execute_pending(db, run, max_jobs, should_stop)
    if "analyze" in run.steps and max_jobs is None:
        batch = db.get(Batch, run.batch_id)
        assert batch is not None
        if plan_jobs(db, run, batch):
            _execute_pending(db, run, None)
    return _finalize(db, run)


def _execute_pending(
    db: Session, run: BatchRun, max_jobs: int | None, should_stop: Callable[[], bool] | None = None
) -> None:
    pending = db.scalars(
        select(BatchJob)
        .where(BatchJob.run_id == run.id, BatchJob.status == JobStatus.pending)
        .order_by(BatchJob.step, BatchJob.lead_id)
    ).all()
    chunk = pending if max_jobs is None else pending[:max_jobs]
    if should_stop and should_stop():
        return
    # 专项补查逐店复查资格后才访问网站，避免访问已有人补齐邮箱或刚刚拒收的门店。
    backfill = email_backfill.PHASE in run.steps
    scans = {} if backfill else _prefetch_websites(db, chunk)
    for j in chunk:
        if should_stop and should_stop():
            break
        j.status, j.started_at, j.attempts = JobStatus.running, datetime.now(UTC), j.attempts + 1
        db.commit()
        try:
            if j.step == "contacts":
                scan = _collect_email(db, run, j, should_stop) if backfill else _collect_contacts(db, run, j, scans)
                j.contact_result = scan
                if scan.get("pages_failed") and not scan.get("skipped"):
                    j.status = JobStatus.failed
                    reason = "部分读取" if scan.get("pages_ok") else "读取失败"
                    details = "；".join(p["error"] for p in scan.get("page_errors", []))
                    j.error = f"{reason}：{scan['pages_failed']} 个页面未读取" + (f"；{details}" if details else "")
                else:
                    j.status, j.error = JobStatus.succeeded, None
                j.finished_at = datetime.now(UTC)
                db.commit()
                continue
            asset = db.get(MenuAsset, j.target_id) if j.target_id else None
            if asset is None:
                raise RunError("目标文件不存在")
            if j.step == "fetch":
                asset = menu_service.fetch_asset(db, asset)
                if asset.fetch_status != FetchStatus.fetched:
                    raise RunError(asset.fetch_error or "抓取失败")
                j.result_id = asset.id
            elif j.step == "analyze":
                a, _ = menu_service.run_analysis(db, asset, engine="rules")
                if a.status == AnalysisStatus.failed:
                    raise RunError(a.error or "分析失败")
                j.result_id = a.id
            j.status, j.error = JobStatus.succeeded, None
        except Exception as e:  # 单个 job 失败不终止整批
            db.rollback()
            j = db.get(BatchJob, j.id)  # type: ignore[assignment]
            assert j is not None
            if j.step == "contacts":
                j.contact_result = {
                    "pages_ok": 0,
                    "pages_failed": 1,
                    "found": 0,
                    "execution_error": True,
                    "page_errors": [{"error": f"{e.__class__.__name__}: {e}"[:200]}],
                }
            j.status, j.error = JobStatus.failed, f"{e.__class__.__name__}: {e}"[:2000]
        j.finished_at = datetime.now(UTC)
        db.commit()


def _prefetch_websites(db: Session, jobs: Sequence[BatchJob]) -> dict[str, Any]:
    """并行读取这一块 contacts job 涉及的官网（只有网络访问，在线程里不碰数据库会话）。"""
    from app.modules.sales import contacts

    ids = [job.lead_id for job in jobs if job.step == "contacts"]
    if not ids:
        return {}
    urls = [
        lead.website
        for lead in db.scalars(select(Lead).where(Lead.id.in_(ids)))
        if lead.website
        and lead.website in contacts.crawl_sources(lead)
        and contacts.cached_scan(lead, lead.website) is None
    ]
    return contacts.scan_websites(urls) if urls else {}


def _collect_email(db: Session, run: BatchRun, j: BatchJob, should_stop: Callable[[], bool] | None) -> dict[str, Any]:
    from app.core import audit

    scan = email_backfill.collect(db, run.batch_id, j.lead_id, j.contact_result, should_stop)
    audit.record(
        db, None, "backfill_email", "lead", j.lead_id, after={"run_id": str(run.id), "by": run.started_by, **scan}
    )
    return scan


def _collect_contacts(db: Session, run: BatchRun, j: BatchJob, scans: dict[str, Any]) -> dict[str, Any]:
    from app.core import audit
    from app.modules.sales import contacts  # 延迟导入：sales 依赖 leads

    lead = db.get(Lead, j.lead_id)
    if lead is None:
        raise RunError("门店不存在")
    website_scan = scans.get(lead.website) if lead.website else None
    if isinstance(website_scan, Exception):
        website_scan = {
            "url": lead.website,
            "pages": [{"url": lead.website, "ok": False, "error": str(website_scan)[:300]}],
            "contacts": [],
            "identity_documents": [],
        }
    scan = contacts.collect(db, lead, website_scan)
    audit.record(
        db, None, "record_contacts", "lead", lead.id, after={"run_id": str(run.id), "by": run.started_by, **scan}
    )
    return scan


def _finalize(db: Session, run: BatchRun) -> BatchRun:
    jobs = db.scalars(select(BatchJob).where(BatchJob.run_id == run.id)).all()
    totals = {s.value: sum(1 for j in jobs if j.status == s) for s in JobStatus}
    run.totals = {**totals, **contact_totals(db, jobs)}
    if email_backfill.PHASE in run.steps:
        results = [job.contact_result or {} for job in jobs]
        run.totals.update(
            total=len(jobs),
            with_email=sum(bool(s.get("with_email")) for s in results),
            emails_added=sum(s.get("recorded", 0) for s in results),
            stores_added=sum(bool(s.get("recorded")) for s in results),
            skipped=sum(bool(s.get("skipped")) for s in results),
        )
    if totals["pending"] or totals["running"]:
        run.status = RunStatus.running
    else:
        run.status = RunStatus.completed_with_failures if totals["failed"] else RunStatus.completed
        run.finished_at = datetime.now(UTC)
    db.commit()
    db.refresh(run)
    return run


def contact_snapshot(db: Session, job: BatchJob, lead: Lead | None = None) -> dict | None:
    """旧记录只采用发生在这次 job 时间范围内的扫描，避免把后续重试当作历史结果。"""
    if job.contact_result is not None:
        return job.contact_result
    lead = lead if lead is not None else db.get(Lead, job.lead_id)
    scan = ((lead.raw or {}).get("contacts_scan") if lead else None) or {}
    try:
        at = datetime.fromisoformat(scan["at"])
        if job.started_at and job.finished_at and job.started_at <= at <= job.finished_at:
            return scan
    except (KeyError, TypeError, ValueError):
        pass
    return None


def contact_snapshots(db: Session, jobs: Sequence[BatchJob]) -> dict[uuid.UUID, dict | None]:
    old_ids = [j.lead_id for j in jobs if j.step == "contacts" and j.contact_result is None]
    leads = {lead.id: lead for lead in db.scalars(select(Lead).where(Lead.id.in_(old_ids)))} if old_ids else {}
    return {j.id: contact_snapshot(db, j, leads.get(j.lead_id)) for j in jobs if j.step == "contacts"}


def contact_totals(
    db: Session, jobs: Sequence[BatchJob], snapshots: dict[uuid.UUID, dict | None] | None = None
) -> dict[str, int]:
    contacts = [j for j in jobs if j.step == "contacts"]
    if not contacts:
        return {}
    snapshots = snapshots if snapshots is not None else contact_snapshots(db, contacts)
    counts = dict.fromkeys(
        [
            "read_complete",
            "read_partial",
            "read_failed",
            "read_unknown",
            "no_website",
            "with_contacts",
            "with_email",
            "with_phone",
            "with_social",
            "with_recommended",
            "ai_pending",
            "auto_admitted",
            "admission_pending",
        ],
        0,
    )
    for job in contacts:
        if job.status not in {JobStatus.succeeded, JobStatus.failed}:
            continue
        scan = snapshots[job.id]
        if scan is None or scan.get("execution_error"):
            counts["read_unknown"] += 1
            continue
        for key in ("with_email", "with_phone", "with_social"):
            counts[key] += int(bool(scan.get(key)))
        auto = scan.get("auto_admission") or {}
        if auto.get("allowed", 0):
            counts["auto_admitted"] += 1
        if auto.get("unknown", 0):
            counts["admission_pending"] += 1
        if scan.get("found", 0):
            counts["with_contacts"] += 1
            if scan.get("recommended", 0):
                counts["with_recommended"] += 1
            if scan.get("ai_status") != "completed" and "skipped" not in scan:
                counts["ai_pending"] += 1
        if scan.get("pages_failed", 0):
            counts["read_partial" if scan.get("pages_ok", 0) else "read_failed"] += 1
        elif scan.get("pages_ok", 0):
            counts["read_complete"] += 1
        elif scan.get("skipped"):
            continue
        elif scan.get("website"):
            counts["read_unknown"] += 1
        else:
            counts["no_website"] += 1
    # Historical snapshots did not store channel counts; do not display invented zeros.
    if any(
        job.status in {JobStatus.succeeded, JobStatus.failed}
        and not all(key in (snapshots[job.id] or {}) for key in ("with_email", "with_phone", "with_social"))
        for job in contacts
    ):
        for key in ("with_email", "with_phone", "with_social"):
            counts.pop(key)
    return counts
