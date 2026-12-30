"""当前联系方式的只读投影。名单统计、分页、详情和导出共用可见性与选择规则。"""

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy import ARRAY, Uuid, any_, literal, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.integrations.social_profiles import identity
from app.modules.leads.models import Lead
from app.modules.sales import contact_ranking, contacts
from app.modules.sales.contact_visibility import SOCIAL, contact_issue, visible_contacts
from app.modules.sales.models import Channel, ChannelEligibility, Suppression, SuppressionScope


def _suppression_key(value: str) -> str:
    value = value.strip()
    return value.lower() if "@" in value and "://" not in value else identity("other_social", value)


def current_contacts(db: Session, identities: list[UUID]) -> list[ChannelEligibility]:
    if not identities:
        return []
    rows = db.scalars(
        select(ChannelEligibility)
        .where(ChannelEligibility.lead_id == any_(literal(identities, type_=ARRAY(Uuid))))
        .order_by(ChannelEligibility.channel, ChannelEligibility.created_at, ChannelEligibility.id)
    )
    return [row for row in visible_contacts(rows) if (row.contact_ref or "").strip()]


def _phone_digits(value: str) -> str:
    return re.sub(r"[\s+().-]", "", value)


@dataclass
class ContactInfo:
    rows: list[ChannelEligibility] = field(default_factory=list)
    issues: dict[UUID, str] = field(default_factory=dict)
    state: str = "unknown"
    scan_kind: str | None = None
    checked_at: str | None = None
    pending: bool = False
    unconfirmed: int = 0

    def matches(self, state: str | None) -> bool:
        if state == "recorded":
            return bool(self.rows)
        if state == "selectable":
            return len(self.rows) > len(self.issues)
        if state == "pending":
            return self.pending
        return not state or self.state == state

    def has_channel(self, channel: str) -> bool:
        return any(row.channel in SOCIAL if channel == "social" else row.channel == channel for row in self.rows)

    def contains(self, text: str) -> bool:
        term = text.casefold()
        digits = _phone_digits(term)
        for row in self.rows:
            value = row.contact_ref or ""
            if term in value.casefold():
                return True
            if row.channel in (Channel.phone, Channel.whatsapp) and digits.isdigit() and digits in _phone_digits(value):
                return True
        return False

    def public(self, lead: Lead) -> dict:
        previews = []
        for row in self.rows:
            assessment = contact_ranking.stored(lead, row.channel.value, row.contact_ref) or {}
            note = assessment.get("reason") if assessment.get("method") == "manual" else None
            if not note and row.conditions:
                note = row.conditions.get("note")
            previews.append(
                {
                    "id": str(row.id),
                    "channel": row.channel.value,
                    "contact_ref": row.contact_ref,
                    "contact_source": row.contact_source,
                    "contact_collected_at": row.contact_collected_at.isoformat() if row.contact_collected_at else None,
                    "selectable": row.id not in self.issues,
                    "reason": self.issues.get(row.id),
                    "recommended": assessment.get("recommendation") == "recommended",
                    "note": note,
                }
            )
        previews.sort(key=lambda p: (not p["selectable"], not p["recommended"]))
        return {
            "contacts": previews,
            "contact_state": self.state,
            "scan_kind": self.scan_kind,
            "needs_lookup": self.pending,
            "unconfirmed_sources": self.unconfirmed,
        }


def _timestamp(value: str | None) -> datetime | None:
    try:
        at = datetime.fromisoformat(value or "")
        return at if at.tzinfo else None
    except (TypeError, ValueError):
        return None


def _latest_runs(db: Session, ids: list[UUID]) -> dict:
    from app.modules.leads.runs import BatchJob, BatchRun, JobStatus

    # 专项邮箱补查不覆盖 contacts_scan。只取各店最近一个有效任务，失败时也显示实际尝试时间。
    jobs = db.execute(
        select(BatchJob.lead_id, BatchJob.contact_result, BatchJob.finished_at, BatchRun.steps)
        .join(BatchRun, BatchRun.id == BatchJob.run_id)
        .where(
            BatchJob.lead_id == any_(literal(ids, type_=ARRAY(Uuid))),
            BatchJob.step == "contacts",
            BatchJob.finished_at.is_not(None),
            BatchJob.status.in_([JobStatus.succeeded, JobStatus.failed]),
            BatchJob.contact_result["skipped"].astext.is_distinct_from("true"),
        )
        .ext(distinct_on(BatchJob.lead_id))
        .order_by(BatchJob.lead_id, BatchJob.finished_at.desc(), BatchJob.id.desc())
    )
    return {job.lead_id: job for job in jobs}


def _lookup(info: ContactInfo, lead: Lead, stopped: bool, latest) -> None:
    full = (lead.raw or {}).get("contacts_scan") or {}
    scan = full
    signature = contacts.source_signature(lead)
    info.checked_at = full.get("at")
    info.scan_kind = "contacts" if full else None
    info.unconfirmed = len(set(full.get("unconfirmed_phones") or []) - {c.contact_ref for c in info.rows})
    previous = _timestamp(info.checked_at)
    if latest and (not previous or latest.finished_at > previous):
        result = latest.contact_result or {}
        if "email_backfill" in latest.steps or result.get("execution_error") or not full:
            info.scan_kind = "email_backfill" if "email_backfill" in latest.steps else "contacts"
            info.checked_at = latest.finished_at.isoformat()
            scan = result

    if stopped or lead.screening_class.value.startswith("excluded"):
        info.state = "skipped"
        return
    if scan.get("pages_failed") or scan.get("execution_error"):
        info.state = "partial" if scan.get("pages_ok") else "failed"
    elif scan.get("found"):
        info.state = "found"
    elif scan.get("pages_ok"):
        info.state = "empty"
    elif info.scan_kind or info.rows:
        info.state = "unknown"
    else:
        info.state = "unsearched" if signature else "no_source"
    changed = bool(full.get("source_signature") and full["source_signature"] != signature) or (
        "website" in full and full["website"] != lead.website
    )
    info.pending = bool(
        signature
        and (not full or changed or full.get("pages_failed") or info.state in ("partial", "failed", "unknown"))
    )


def _snapshots(db: Session, ids: list[UUID]) -> Iterable[Lead]:
    # 跨页统计只读来源与扫描摘要，避免全量加载 HTML、页面缓存及 AI 证据。
    query = select(
        Lead.id,
        Lead.screening_class,
        Lead.website,
        Lead.raw["contacts_scan"],
        Lead.raw["overture"],
        Lead.raw["source_sync"]["candidates"],
        Lead.raw["google_places_link"]["place_id"],
    ).where(Lead.id == any_(literal(ids, type_=ARRAY(Uuid))))
    for key, screening, website, scan, overture, candidates, place_id in db.execute(query):
        yield Lead(
            id=key,
            screening_class=screening,
            website=website,
            raw={
                "contacts_scan": scan,
                "overture": overture,
                "source_sync": {"candidates": candidates or []},
                "google_places_link": {"place_id": place_id},
            },
        )


def index(
    db: Session, ids: list[UUID], leads: list[Lead] | None = None, *, scan_status: bool = True
) -> dict[UUID, ContactInfo]:
    if not ids:
        return {}
    output = {key: ContactInfo() for key in ids}
    stopped = set(
        db.scalars(
            select(Suppression.lead_id).where(
                Suppression.scope == SuppressionScope.lead, Suppression.lead_id == any_(literal(ids, type_=ARRAY(Uuid)))
            )
        )
    )
    # 联系值拒收跨负责人、跨门店有效。仅输出该值是否拒收，不输出其他门店的信息。
    blocked = {
        _suppression_key(value)
        for value in db.scalars(select(Suppression.contact_ref).where(Suppression.scope == SuppressionScope.contact))
        if value
    }
    for row in current_contacts(db, ids):
        info = output[row.lead_id]
        info.rows.append(row)
        if row.lead_id in stopped:
            info.issues[row.id] = "整店已停止联系"
        elif _suppression_key(row.contact_ref or "") in blocked:
            info.issues[row.id] = "该联系方式已拒收或退订"
        elif reason := contact_issue(row):
            info.issues[row.id] = reason
    if scan_status:
        latest = _latest_runs(db, ids)
        for lead in leads if leads is not None else _snapshots(db, ids):
            _lookup(output[lead.id], lead, lead.id in stopped, latest.get(lead.id))
    return output


def _cell(value: str | None) -> str:
    text = value or ""
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def export_csv(db: Session, ids: list[UUID]) -> str:
    """请求会话按门店归属过滤。导出范围只取本次请求中仍可见的门店，一行一条联系方式。"""
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["门店 ID", "门店", "邮编", "负责人", "渠道", "联系方式", "来源", "记录时间", "状态"])
    leads = db.execute(
        select(Lead.id, Lead.name, Lead.postcode, Lead.assigned_to).where(Lead.id.in_(ids)).order_by(Lead.name, Lead.id)
    ).all()
    by_id = index(db, [lead.id for lead in leads], scan_status=False)
    for lead in leads:
        info = by_id[lead.id]
        for row in info.rows:
            values = [
                str(lead.id),
                lead.name,
                lead.postcode,
                lead.assigned_to,
                row.channel.value,
                row.contact_ref,
                row.contact_source,
                row.contact_collected_at.isoformat() if row.contact_collected_at else "",
                info.issues.get(row.id, "可选择"),
            ]
            writer.writerow([_cell(v) for v in values])
    return stream.getvalue()
