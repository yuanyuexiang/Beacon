"""沟通进度与单家历史查询，不处理写操作。"""

import uuid
from collections import defaultdict
from datetime import datetime

from sqlalchemy import ARRAY, Uuid, any_, literal, select
from sqlalchemy.orm import Session, load_only

from app.modules.gmail.models import EmailDelivery
from app.modules.outreach.models import ChannelAccount, Conversation, OutreachDelivery
from app.modules.sales import service
from app.modules.sales.models import (
    SENT,
    Event,
    EventKind,
    ManualTask,
    Suppression,
    SuppressionScope,
    TaskStatus,
)
from app.modules.sales.preparation import Preparation


def tasks_for(db: Session, lead_id: uuid.UUID) -> list[ManualTask]:
    return list(
        db.scalars(
            select(ManualTask)
            .where(ManualTask.lead_id == lead_id)
            .order_by(ManualTask.created_at.desc(), ManualTask.id.desc())
        )
    )


def task_public(task: ManualTask) -> dict:
    return {
        "id": str(task.id),
        "lead_id": str(task.lead_id),
        "eligibility_id": str(task.eligibility_id),
        "content_id": str(task.content_id),
        "channel": task.channel.value,
        "status": task.status.value,
        "status_reason": task.status_reason,
        "execution_mode": task.execution_mode,
        "preparation_group_id": str(task.preparation_group_id) if task.preparation_group_id else None,
        "assigned_to": task.assigned_to or task.created_by,
        "follow_up_at": task.follow_up_at,
        "sent_at": task.sent_at,
        "source_batch_id": str(task.source_batch_id) if task.source_batch_id else None,
    }


def progress(db: Session, identities: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    result: dict[uuid.UUID, dict] = {
        i: {"status": "not_started", "task_id": None, "draft_id": None} for i in identities
    }
    if not identities:
        return result
    lead_ids = any_(literal(identities, type_=ARRAY(Uuid)))
    tasks = list(
        db.scalars(
            select(ManualTask)
            .options(
                load_only(
                    ManualTask.lead_id,
                    ManualTask.status,
                    ManualTask.created_at,
                    ManualTask.sent_at,
                    ManualTask.sent_recorded_at,
                    ManualTask.execution_mode,
                )
            )
            .where(ManualTask.lead_id == lead_ids)
            .order_by(ManualTask.created_at.desc())
        )
    )
    drafts = list(
        db.scalars(
            select(Preparation)
            .options(load_only(Preparation.lead_id, Preparation.eligibility_id, Preparation.content_id))
            .where(Preparation.lead_id == lead_ids, Preparation.status == "draft")
            .order_by(Preparation.created_at.desc())
        )
    )
    events = list(
        db.scalars(
            select(Event)
            .options(load_only(Event.lead_id, Event.kind, Event.recorded_at, Event.occurred_at))
            .where(Event.lead_id == lead_ids)
            .order_by(Event.recorded_at.desc())
        )
    )
    suppressed = set(
        db.scalars(
            select(Suppression.lead_id).where(
                Suppression.lead_id == lead_ids, Suppression.scope == SuppressionScope.lead
            )
        )
    )
    task_ids = any_(literal([task.id for task in tasks], type_=ARRAY(Uuid)))
    email_records = {
        d.task_id: d
        for d in db.execute(
            select(EmailDelivery.task_id, EmailDelivery.status).where(EmailDelivery.task_id == task_ids)
        )
    }
    from app.modules.mobile.models import Execution

    mobile_jobs = {
        j.task_id: j
        for j in db.execute(
            select(Execution.task_id, Execution.status, Execution.finished_at).where(Execution.task_id == task_ids)
        )
    }
    # 已提交也进入跟进流程，但不伪造 sent_at 或计入已发送统计。
    submitted_at = {j.task_id: j.finished_at for j in mobile_jobs.values() if j.status == "submitted"}
    conversation_ids = set(db.scalars(select(Conversation.lead_id).where(Conversation.lead_id == lead_ids)))
    by_task: dict[uuid.UUID, list[ManualTask]] = defaultdict(list)
    by_draft: dict[uuid.UUID, list[Preparation]] = defaultdict(list)
    by_reply: dict[uuid.UUID, Event] = {}
    last_inbound: dict[uuid.UUID, datetime] = {}
    for task in tasks:
        by_task[task.lead_id].append(task)
    for draft in drafts:
        by_draft[draft.lead_id].append(draft)
    for event in events:
        conversation_ids.add(event.lead_id)
        if event.kind in (EventKind.reply, EventKind.reject, EventKind.unsubscribe):
            when = event.occurred_at or event.recorded_at
            last_inbound[event.lead_id] = max(when, last_inbound.get(event.lead_id, when))
        if event.kind == EventKind.reply:
            by_reply.setdefault(event.lead_id, event)
    for identity in identities:
        ts = by_task[identity]
        ds = by_draft[identity]
        reply = by_reply.get(identity)
        outbound = next((t for t in ts if t.status in SENT or t.id in submitted_at), None)
        active = next((t for t in ts if t.status in service.OPEN_STATUSES), None)
        state = "not_started"
        if identity in suppressed:
            state = "suppressed"
        elif reply and (
            not outbound
            or reply.recorded_at > (outbound.sent_recorded_at or submitted_at.get(outbound.id) or outbound.created_at)
        ):
            state = "replied"
        elif active:
            state = "paused" if active.status == TaskStatus.paused else "pending"
            if active.execution_mode == "mobile" and active.status != TaskStatus.paused:
                phone_job = mobile_jobs.get(active.id)
                state = {
                    "queued": "queued",
                    "claimed": "sending",
                    "sending": "sending",
                    "unknown": "send_unknown",
                    "failed": "send_failed",
                    "needs_action": "phone_action",
                    "unavailable": "completed",
                    "request_submitted": "waiting_acceptance",
                }.get(phone_job.status if phone_job else "", "awaiting_send")
            if active.execution_mode == "gmail" and active.status != TaskStatus.paused:
                delivery = email_records.get(active.id)
                state = {
                    "ready": "queued",
                    "queued": "queued",
                    "queued_paused": "paused",
                    "sending": "sending",
                    "failed": "send_failed",
                    "blocked": "send_failed",
                    "unknown": "send_unknown",
                }.get(delivery.status if delivery else "", "awaiting_send")
        elif outbound:
            state = "waiting_reply"
        elif any(t.status == TaskStatus.completed for t in ts):
            state = "completed"
        elif ds:
            state = "preparing"
        elif ts or identity in conversation_ids:
            state = "recorded"
        unresolved = next(
            (
                t
                for t in ts
                if any(row and row.status == "unknown" for row in (mobile_jobs.get(t.id), email_records.get(t.id)))
            ),
            None,
        )
        if unresolved and state != "suppressed":
            state = "send_unknown"
        selected_task = unresolved or active or outbound
        contacts_at = [
            t.sent_at or t.sent_recorded_at or submitted_at.get(t.id)
            for t in ts
            if t.status in SENT or t.id in submitted_at
        ]
        contacts_at.append(last_inbound.get(identity))
        last_contact = max((dt for dt in contacts_at if dt), default=None)
        result[identity] = {
            "status": state,
            "last_contact_at": last_contact.isoformat() if last_contact else None,
            "task_id": str(selected_task.id) if selected_task else None,
            "draft_id": str(ds[0].id) if ds else None,
            "contact_selected": bool(ds and ds[0].eligibility_id),
            "content_selected": bool(ds and ds[0].content_id),
        }
    return result


def timeline(db: Session, lead_id: uuid.UUID) -> dict:
    items: list[dict] = []
    ts = tasks_for(db, lead_id)
    by_id = {t.id: t for t in ts}
    ids = list(by_id)
    for t in ts:
        if t.status in SENT:
            items.append(
                {
                    "id": "task:" + str(t.id),
                    "direction": "outbound",
                    "channel": t.channel.value,
                    "at": t.sent_at or t.created_at,
                    "summary": t.notes or "已记录发送",
                    "status": t.status.value,
                    "source": "manual"
                    if t.status == TaskStatus.sent_manual
                    else "gmail"
                    if t.status == TaskStatus.sent_email
                    else "meta",
                    "task_id": str(t.id),
                }
            )
    for e in db.scalars(select(Event).where(Event.lead_id == lead_id)):
        source = (
            "gmail"
            if e.event_key.startswith("gmail")
            else "meta"
            if e.event_key.startswith("meta")
            else "mobile"
            if e.event_key.startswith("mobile:")
            else "manual"
        )
        items.append(
            {
                "id": "event:" + str(e.id),
                "direction": "inbound" if e.kind != EventKind.note else "note",
                "channel": e.channel.value if e.channel else None,
                "at": e.occurred_at or e.recorded_at,
                "summary": (e.payload or {}).get("summary") or (e.payload or {}).get("intent") or e.kind.value,
                "status": e.kind.value,
                "source": source,
                "actions": e.actions or [],
            }
        )
    deliveries = []
    records: list[EmailDelivery | OutreachDelivery] = [
        *db.scalars(select(EmailDelivery).where(EmailDelivery.task_id.in_(ids))),
        *db.scalars(select(OutreachDelivery).where(OutreachDelivery.task_id.in_(ids))),
    ]
    for d in records:
        task = by_id[d.task_id]
        deliveries.append(
            {
                "id": str(d.id),
                "task_id": str(d.task_id),
                "channel": task.channel.value,
                "status": d.status,
                "source": "gmail" if isinstance(d, EmailDelivery) else "meta",
                "at": d.sent_at or d.created_at,
                "error": d.last_error,
                "message_id": d.gmail_message_id if isinstance(d, EmailDelivery) else d.platform_message_id,
            }
        )
    from app.modules.mobile.models import Execution

    for phone_job in db.execute(
        select(
            Execution.id,
            Execution.task_id,
            Execution.status,
            Execution.error,
            Execution.finished_at,
            Execution.created_at,
            Execution.snapshot["channel"].astext.label("channel"),
        ).where(Execution.task_id.in_(ids))
    ):
        deliveries.append(
            {
                "id": str(phone_job.id),
                "task_id": str(phone_job.task_id),
                "channel": phone_job.channel or "whatsapp",
                "status": phone_job.status,
                "source": "mobile",
                "at": phone_job.finished_at or phone_job.created_at,
                "error": phone_job.error,
                "message_id": None,
            }
        )
    conversations = [
        {
            "id": str(c.id),
            "channel": account.platform,
            "at": c.last_inbound_at,
            "summary": c.last_message or "已收到平台消息",
            "source": "meta",
        }
        for c, account in db.execute(
            select(Conversation, ChannelAccount)
            .join(ChannelAccount, Conversation.account_id == ChannelAccount.id)
            .where(Conversation.lead_id == lead_id)
        )
    ]
    return {"timeline": sorted(items, key=lambda x: x["at"]), "deliveries": deliveries, "conversations": conversations}
