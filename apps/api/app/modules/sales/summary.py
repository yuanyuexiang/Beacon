"""D9：成本与批次汇总。统计以去重门店为主；零分母写“不适用”；多渠道结果单列，不相加冒充客户数。"""

import csv
import io
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session, load_only

from app.integrations.social_profiles import identity
from app.modules.content.models import ContentPiece, ContentStatus
from app.modules.leads.models import Batch, BatchLead, Lead, ScreeningClass
from app.modules.menus.models import FetchStatus, MenuAnalysis, MenuAsset
from app.modules.sales import channel_conditions
from app.modules.sales.contact_visibility import visible_contacts
from app.modules.sales.models import SENT as SENT_STATUSES
from app.modules.sales.models import (
    ChannelEligibility,
    CostEntry,
    Eligibility,
    Event,
    EventKind,
    ManualTask,
    Suppression,
    SuppressionScope,
)

POSITIVE_INTENTS = {"positive", "quote"}


def _ratio(n: int, d: int) -> dict:
    return {
        "numerator": n,
        "denominator": d,
        "value": round(n / d, 3) if d else None,
        "note": None if d else "不适用（分母为零）",
    }


def _latest_reviewed_confirmed(db: Session, asset_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """返回“最新分析版本已审核且至少一个已确认问题”的 asset_id 集合。"""
    # 每个文件仅取最新版本，避免把历史审核结果算入本次统计。
    latest = (
        select(MenuAnalysis.asset_id, MenuAnalysis.review_state, MenuAnalysis.issues)
        .where(MenuAnalysis.asset_id.in_(asset_ids))
        .ext(distinct_on(MenuAnalysis.asset_id))
        .order_by(MenuAnalysis.asset_id, MenuAnalysis.version.desc())
    )
    return {
        a.asset_id
        for a in db.execute(latest)
        if a.review_state == "reviewed"
        and any(i.get("confirmed") is True and not i.get("deleted") for i in a.issues or [])
    }


def _sent_task_batches(memberships: list, tasks: list[ManualTask]) -> dict[str, uuid.UUID | None]:
    result = {}
    for task in tasks:
        source = task.source_batch_id
        if source is None:
            possible = [batch_id for batch_id, created_at in memberships if created_at <= task.created_at]
            source = possible[0] if len(possible) == 1 else None
        result[str(task.id)] = source
    return result


def _reply_batch(
    event: Event,
    sent: list[ManualTask],
    sources: dict[str, uuid.UUID | None],
    contacts: dict[uuid.UUID, ChannelEligibility],
) -> uuid.UUID | None:
    payload = event.payload or {}
    if task_id := payload.get("task_id"):
        return sources.get(str(task_id))

    reply_at = event.occurred_at or event.recorded_at
    prior = [task for task in sent if (task.sent_at or task.created_at) <= reply_at]
    if contact_id := payload.get("eligibility_id"):
        prior = [task for task in prior if str(task.eligibility_id) == str(contact_id)]
    elif contact_ref := payload.get("contact_ref"):
        prior = [
            task
            for task in prior
            if (event.channel is None or task.channel == event.channel)
            and task.eligibility_id in contacts
            and contacts[task.eligibility_id].contact_ref == contact_ref
        ]
    else:
        # Preserve unambiguous replies through a different channel for historical events.
        same_channel = [task for task in prior if task.channel == event.channel]
        prior = same_channel or prior
    candidates = {sources[str(task.id)] for task in prior}
    return next(iter(candidates)) if len(candidates) == 1 else None


def per_lead_rows(db: Session, batch: Batch) -> list[dict]:
    members = db.scalars(
        select(Lead)
        .join(BatchLead)
        .where(BatchLead.batch_id == batch.id)
        .options(load_only(Lead.id, Lead.name, Lead.source_key, Lead.screening_class, Lead.entity_status, Lead.website))
        .order_by(BatchLead.sample_order.nulls_last(), Lead.id)
    ).all()
    ids = [lead.id for lead in members]
    if not ids:
        return []
    by_asset: dict[uuid.UUID, list[MenuAsset]] = defaultdict(list)
    by_contact: dict[uuid.UUID, list[ChannelEligibility]] = defaultdict(list)
    by_task: dict[uuid.UUID, list[ManualTask]] = defaultdict(list)
    by_event: dict[uuid.UUID, list[Event]] = defaultdict(list)
    memberships: dict[uuid.UUID, list] = defaultdict(list)
    for asset in db.scalars(
        select(MenuAsset)
        .where(MenuAsset.lead_id.in_(ids))
        .options(load_only(MenuAsset.lead_id, MenuAsset.kind, MenuAsset.fetch_status))
    ):
        by_asset[asset.lead_id].append(asset)
    reviewed = _latest_reviewed_confirmed(
        db, [a.id for group in by_asset.values() for a in group if a.fetch_status == FetchStatus.fetched]
    )
    for eligibility in db.scalars(select(ChannelEligibility).where(ChannelEligibility.lead_id.in_(ids))):
        by_contact[eligibility.lead_id].append(eligibility)
    for task in db.scalars(select(ManualTask).where(ManualTask.lead_id.in_(ids), ManualTask.status.in_(SENT_STATUSES))):
        by_task[task.lead_id].append(task)
    legacy = [k for k, items in by_task.items() if any(t.source_batch_id is None for t in items)]
    if legacy:
        for lead_id, bid, created in db.execute(
            select(BatchLead.lead_id, Batch.id, Batch.created_at).join(Batch).where(BatchLead.lead_id.in_(legacy))
        ):
            memberships[lead_id].append((bid, created))
    for ev in db.scalars(select(Event).where(Event.lead_id.in_(ids))):
        by_event[ev.lead_id].append(ev)
    approved_ids = set(
        db.scalars(
            select(ContentPiece.lead_id)
            .distinct()
            .where(ContentPiece.lead_id.in_(ids), ContentPiece.status == ContentStatus.approved)
        )
    )
    blocked = set(
        db.scalars(
            select(Suppression.lead_id).where(Suppression.scope == SuppressionScope.lead, Suppression.lead_id.in_(ids))
        )
    )
    blocked_contacts = {
        v.strip().lower() if "@" in v and "://" not in v else identity("other_social", v)
        for v in db.scalars(select(Suppression.contact_ref).where(Suppression.scope == SuppressionScope.contact))
        if v
    }
    rows = []
    checked_at = datetime.now(UTC)
    for lead in members:
        assets = by_asset[lead.id]
        fetched = [a for a in assets if a.fetch_status == FetchStatus.fetched]
        confirmed_assets = any(a.id in reviewed for a in fetched)
        eligs = by_contact[lead.id]
        suppressed = lead.id in blocked
        # 当前可联系渠道按展示规则统计，历史回复归属仍需匹配全部原始联系方式。
        allowed = [
            e
            for e in visible_contacts(eligs)
            if e.eligibility == Eligibility.allowed
            and (
                e.contact_ref.strip().lower()
                if e.contact_ref and e.channel.value == "email"
                else identity("other_social", e.contact_ref or "")
            )
            not in blocked_contacts
            and e.contact_usable != "invalid"
            and not (e.review_due_at and e.review_due_at < checked_at)
            and (
                e.channel.value not in channel_conditions.STRICT_CHANNELS
                or not channel_conditions.missing(e.channel.value, e.conditions, checked_at)
            )
        ]
        sent = by_task[lead.id]
        sources = _sent_task_batches(memberships[lead.id], sent)
        tasks = [t for t in sent if sources[str(t.id)] == batch.id]
        events = by_event[lead.id]
        contacts = {contact.id: contact for contact in eligs}
        replies = [
            event
            for event in events
            if event.kind == EventKind.reply and _reply_batch(event, sent, sources, contacts) == batch.id
        ]
        intents = {str((e.payload or {}).get("intent") or "unknown") for e in replies}
        approved = lead.id in approved_ids
        rows.append(
            {
                "lead_id": str(lead.id),
                "source_key": lead.source_key,
                "name": lead.name,
                "screening_class": lead.screening_class.value,
                "entity_status": lead.entity_status.value,
                "website": lead.website or "",
                "assets": len(assets),
                "menu_obtained": bool(fetched),
                "asset_kinds": ",".join(sorted({a.kind.value for a in fetched})),
                "issue_confirmed": bool(confirmed_assets),
                "content_approved": approved,
                "channels_allowed": ",".join(sorted({e.channel.value for e in allowed})),
                "suppressed": suppressed,
                "is_candidate": lead.screening_class == ScreeningClass.candidate,
                "contactable": bool(confirmed_assets)
                and lead.screening_class == ScreeningClass.candidate
                and bool(allowed)
                and not suppressed,
                "sent": bool(tasks),
                "sent_channels": ",".join(sorted({task.channel.value for task in tasks})),
                "replied": bool(replies),
                "reply_channels": ",".join(sorted({e.channel.value for e in replies if e.channel})),
                "positive": bool(intents & POSITIVE_INTENTS),
                "quote_request": "quote" in intents,
                "rejected": any(e.kind in (EventKind.reject, EventKind.unsubscribe) for e in events),
            }
        )
    return rows


def summarize(db: Session, batch: Batch) -> dict:
    rows = per_lead_rows(db, batch)
    n = len(rows)
    m = sum(r["menu_obtained"] for r in rows)
    i = sum(r["issue_confirmed"] for r in rows)
    e = sum(r["contactable"] for r in rows)
    s = sum(r["sent"] for r in rows)
    r_ = sum(r["replied"] for r in rows)
    p = sum(r["positive"] for r in rows)
    q = sum(r["quote_request"] for r in rows)
    by_channel: dict[str, dict[str, int]] = defaultdict(lambda: {"sent": 0, "replied": 0})
    for r in rows:
        for ch in filter(None, r["sent_channels"].split(",")):
            by_channel[ch]["sent"] += 1
        for ch in filter(None, r["reply_channels"].split(",")):
            by_channel[ch]["replied"] += 1
    costs = db.scalars(select(CostEntry).where(CostEntry.batch_id == batch.id)).all()
    cost_by_cat: dict[str, dict] = defaultdict(
        lambda: {"amount_by_currency": defaultdict(Decimal), "minutes": 0, "entries": 0}
    )
    for c in costs:
        cc = cost_by_cat[c.category.value]
        cc["entries"] += 1
        cc["minutes"] += c.minutes or 0
        if c.amount is not None and c.currency:
            cc["amount_by_currency"][c.currency] += c.amount
    currencies = {c.currency for c in costs if c.amount is not None and c.currency}
    total_amount = sum((c.amount for c in costs if c.amount is not None), Decimal(0))
    total_minutes = sum(c.minutes or 0 for c in costs)
    unit = {
        "currency": next(iter(currencies)) if len(currencies) == 1 else None,
        "cost_per_contactable": (str(round(total_amount / e, 2)) if e and len(currencies) == 1 else None),
        "cost_per_positive": (str(round(total_amount / p, 2)) if p and len(currencies) == 1 else None),
        "minutes_per_candidate": round(total_minutes / n, 1) if n else None,
        "minutes_per_contactable": round(total_minutes / e, 1) if e else None,
        "note": "多币种或分母为零时不计算单位成本" if len(currencies) > 1 or not e else None,
    }
    return {
        "batch_key": batch.batch_key,
        "observation_until": batch.observation_until.isoformat() if batch.observation_until else None,
        "counts": {"N": n, "M": m, "I": i, "E": e, "S": s, "R": r_, "P": p, "Q": q},
        "ratios": {
            "M/N": _ratio(m, n),
            "I/M": _ratio(i, m),
            "E/N": _ratio(e, n),
            "R/S": _ratio(r_, s),
            "P/S": _ratio(p, s),
            "Q/S": _ratio(q, s),
        },
        "by_channel": dict(by_channel),
        "costs": {
            k: {
                "amount_by_currency": {cur: str(v) for cur, v in d["amount_by_currency"].items()},
                "minutes": d["minutes"],
                "entries": d["entries"],
            }
            for k, d in cost_by_cat.items()
        },
        "unit_costs": unit,
        "commercial_status": "未验证（无实际触达）" if s == 0 else "观测中，见 observation_until",
    }


def export_csv(db: Session, batch: Batch) -> str:
    rows = per_lead_rows(db, batch)
    buf = io.StringIO()
    if not rows:
        return ""
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()
