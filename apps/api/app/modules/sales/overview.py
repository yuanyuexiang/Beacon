"""客户列表、今日工作和变更标记。"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.auth import current_operator
from app.core.db import get_db
from app.core.models import Operator
from app.modules.leads.models import Batch, BatchLead, Lead
from app.modules.outreach.models import ChannelAccount, Conversation
from app.modules.sales import desk
from app.modules.sales.activity import progress
from app.modules.sales.models import (
    Channel,
    Event,
    ManualTask,
)
from app.modules.sales.preparation import Preparation

router = APIRouter()


@router.get("/revision")
def revision(db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    from app.modules.sales.inbox import revision as current_revision

    return {"revision": current_revision(db, op)}


def customer_query(db: Session, batch_key=None, channel=None, assigned_to=None, q="", preparation_group=None):
    draft_leads = select(Preparation.lead_id).where(Preparation.queued.is_(True), Preparation.status == "draft")
    task_leads = select(ManualTask.lead_id)
    event_leads = select(Event.lead_id)
    conversation_leads = select(Conversation.lead_id).join(ChannelAccount, Conversation.account_id == ChannelAccount.id)
    if channel:
        draft_leads = draft_leads.where(Preparation.channel == channel.value)
        task_leads = task_leads.where(ManualTask.channel == channel)
        event_leads = event_leads.where(Event.channel == channel)
        conversation_leads = conversation_leads.where(ChannelAccount.platform == channel.value)
    if assigned_to:
        task_leads = task_leads.where(func.coalesce(ManualTask.assigned_to, ManualTask.created_by) == assigned_to)
        draft_leads = draft_leads.where(Preparation.assigned_to == assigned_to)
        membership = or_(Lead.id.in_(task_leads), Lead.id.in_(draft_leads))
    else:
        membership = or_(
            Lead.id.in_(task_leads), Lead.id.in_(draft_leads), Lead.id.in_(event_leads), Lead.id.in_(conversation_leads)
        )
    query = select(Lead).where(membership)
    if batch_key:
        batch = db.scalar(select(Batch).where(Batch.batch_key == batch_key))
        if not batch:
            raise HTTPException(404, "名单不存在")
        query = query.where(Lead.id.in_(select(BatchLead.lead_id).where(BatchLead.batch_id == batch.id)))
    if q.strip():
        query = query.where(or_(Lead.name.ilike(f"%{q.strip()}%"), Lead.postcode.ilike(f"%{q.strip()}%")))
    if preparation_group:
        query = query.where(
            Lead.id.in_(select(ManualTask.lead_id).where(ManualTask.preparation_group_id == preparation_group))
        )
    return query


@router.get("/today")
def today(db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    from app.modules.sales.inbox import summaries

    ids = list(db.scalars(customer_query(db).with_only_columns(Lead.id)))
    cache = summaries(db, ids, op)
    return {k: len(v) for k, v in desk.groups(db, cache).items()}


@router.get("/overview")
def overview(
    batch_key: str | None = None,
    channel: Channel | None = None,
    assigned_to: str | None = None,
    q: str = "",
    preparation_group: uuid.UUID | None = None,
    archived: bool = False,
    focus: desk.Focus | None = None,
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    op: Operator = Depends(current_operator),
):
    page, page_size = max(page, 1), min(max(page_size, 1), 100)
    from app.modules.sales.inbox import summaries

    query = customer_query(db, batch_key, channel, assigned_to, q, preparation_group)
    matches = {}
    if focus:
        candidates = list(db.scalars(query.with_only_columns(Lead.id)))
        cache = summaries(db, candidates, op, archived=archived, channel=channel)
        matches = desk.groups(db, cache, archived, channel)[focus]
        query = query.where(Lead.id.in_(matches.keys()))
    else:
        # Only evaluate leads this user has ever archived; ordinary lists keep their SQL pagination.
        from sqlalchemy import String, cast

        from app.core.models import AuditLog

        archived_ids = select(AuditLog.entity_id).where(
            AuditLog.action == "conversation_archive", AuditLog.entity == "lead", AuditLog.operator_id == op.id
        )
        candidates = list(db.scalars(query.with_only_columns(Lead.id).where(cast(Lead.id, String).in_(archived_ids))))
        cache = summaries(db, candidates, op, archived=archived, channel=channel)
        if archived:
            query = query.where(Lead.id.in_([k for k, v in cache.items() if v.archived]))
        else:
            query = query.where(Lead.id.not_in([k for k, v in cache.items() if v.archived and not v.visible]))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    # Latest activity is computed before pagination, rather than sorting just the visible page.
    last_task = (
        select(func.max(ManualTask.updated_at)).where(ManualTask.lead_id == Lead.id).correlate(Lead).scalar_subquery()
    )
    last_event = select(func.max(Event.recorded_at)).where(Event.lead_id == Lead.id).correlate(Lead).scalar_subquery()
    last_draft = (
        select(func.max(Preparation.updated_at)).where(Preparation.lead_id == Lead.id).correlate(Lead).scalar_subquery()
    )
    latest = func.greatest(Lead.created_at, last_task, last_event, last_draft)
    rows = list(db.scalars(query.order_by(latest.desc(), Lead.id).offset((page - 1) * page_size).limit(page_size)))
    states = progress(db, [lead.id for lead in rows])
    cache.update(
        summaries(db, [lead.id for lead in rows if lead.id not in cache], op, archived=archived, channel=channel)
    )
    return {
        "total": total,
        "items": [
            {
                "id": str(lead.id),
                "name": lead.name,
                "postcode": lead.postcode,
                "progress": states[lead.id],
                "last_message": cache[lead.id].last_message,
                "last_at": cache[lead.id].last_at,
                "unread": cache[lead.id].unread,
                "unread_contact": cache[lead.id].unread_contact,
                "focus_contact": matches.get(lead.id),
                "assigned_to": lead.assigned_to,
            }
            for lead in rows
        ],
    }
