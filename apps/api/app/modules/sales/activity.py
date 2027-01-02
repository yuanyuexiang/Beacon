"""沟通进度与单家历史查询，不处理写操作。"""

import uuid
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ARRAY, Uuid, any_, func, literal, select
from sqlalchemy.orm import Session, load_only

from app.modules.gmail.models import EmailDelivery
from app.modules.mobile import mail
from app.modules.mobile.models import Execution
from app.modules.outreach.models import ChannelAccount, Conversation, OutreachDelivery
from app.modules.sales import service
from app.modules.sales.models import (
    SENT,
    Channel,
    ChannelEligibility,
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


def _task_rows(db, lead_ids):
    # 每个执行器对一条任务最多一条记录。只取判定和关联需要的列，不读正文、凭据或设备信息。
    return db.execute(
        select(
            ManualTask.id,
            ManualTask.lead_id,
            ManualTask.eligibility_id,
            ManualTask.status,
            ManualTask.channel,
            ManualTask.created_at,
            ManualTask.opened_at,
            ManualTask.sent_at,
            ManualTask.sent_recorded_at,
            ManualTask.sent_by,
            ManualTask.execution_mode,
            ManualTask.follow_up_at,
            Execution.status.label("phone"),
            Execution.snapshot["engine"].astext.label("engine"),
            Execution.confirmed_by,
            func.coalesce(Execution.finished_at, Execution.updated_at).label("phone_at"),
            EmailDelivery.status.label("gmail"),
            EmailDelivery.gmail_thread_id,
            EmailDelivery.approved_by,
            func.coalesce(EmailDelivery.checked_at, EmailDelivery.updated_at).label("gmail_at"),
            OutreachDelivery.status.label("social"),
            OutreachDelivery.updated_at.label("social_at"),
            OutreachDelivery.approved_by.label("social_by"),
        )
        .outerjoin(Execution, (Execution.task_id == ManualTask.id) & (Execution.lead_id == ManualTask.lead_id))
        .outerjoin(EmailDelivery, EmailDelivery.task_id == ManualTask.id)
        .outerjoin(OutreachDelivery, OutreachDelivery.task_id == ManualTask.id)
        .where(ManualTask.lead_id == lead_ids)
        .order_by(ManualTask.id)
    )


def _phone_source(task) -> str:
    if task.channel != Channel.email:
        return "手机助手"
    if task.engine == mail.THUNDERBIRD.engine:
        return "手机 Thunderbird"
    if task.engine in {mail.GMAIL.engine, mail.ENGINE, mail.CURRENT_ENGINE, mail.COMPOSE_ENGINE}:
        return "手机 Gmail"
    return "手机邮件"


def _active_status(task) -> str:
    if task.status == TaskStatus.paused:
        return "paused"
    if task.execution_mode == "mobile":
        return {
            "queued": "queued",
            "claimed": "sending",
            "sending": "sending",
            "failed": "send_failed",
            "needs_action": "phone_action",
            "unavailable": "completed",
            "request_submitted": "waiting_acceptance",
        }.get(task.phone, "awaiting_send")
    if task.execution_mode == "gmail":
        return {
            "ready": "queued",
            "queued": "queued",
            "queued_paused": "paused",
            "sending": "sending",
            "failed": "send_failed",
            "blocked": "send_failed",
        }.get(task.gmail, "awaiting_send")
    return "pending"


def _reply_source(event) -> str:
    source = (event.payload or {}).get("source")
    if source == "gmail" or event.event_key.startswith("gmail:"):
        return "Gmail 接口"
    if source == "meta" or event.event_key.startswith("meta:"):
        return "Meta 接口"
    if source == "mobile_foreground" or event.event_key.startswith("mobile:"):
        return "手机助手"
    if source == "mobile_notification" or event.event_key.startswith("mobile-notice:"):
        return "手机通知"
    return "人工记录"


@dataclass(frozen=True)
class _Touch:
    channel: Channel
    result: str
    at: datetime
    source: str
    operator: str | None
    task_id: uuid.UUID | None
    contact: ChannelEligibility | None

    def public(self) -> dict:
        return {
            "channel": self.channel.value,
            "result": self.result,
            "at": self.at.isoformat(),
            "source": self.source,
            "operator": self.operator,
            "task_id": str(self.task_id) if self.task_id else None,
            "contact_id": str(self.contact.id) if self.contact else None,
            "contact_ref": self.contact.contact_ref if self.contact else None,
        }


def _task_touches(task, contact) -> Iterator[_Touch]:
    if task.status in SENT:
        source = "人工记录"
        if task.status == TaskStatus.sent_email:
            source = "Gmail 接口"
        elif task.status == TaskStatus.sent_social:
            source = "Meta 接口"
        elif task.execution_mode == "mobile" and task.phone == "sent":
            source = _phone_source(task)
        at = task.sent_at or task.sent_recorded_at or task.created_at
        yield _Touch(task.channel, "sent", at, source, task.sent_by, task.id, contact)
    elif task.phone == "submitted":
        # 手机邮件仅表示提交，不修改 sent_at，也不计入确认已发统计。
        yield _Touch(task.channel, "submitted", task.phone_at, _phone_source(task), task.confirmed_by, task.id, contact)
    for status, at, source, operator in (
        (task.phone, task.phone_at, _phone_source(task), task.confirmed_by),
        (task.gmail, task.gmail_at, "Gmail 接口", task.approved_by),
        (task.social, task.social_at, "Meta 接口", task.social_by),
    ):
        # 同一条任务切换人工执行后，已结算的结果替代旧的失败。未知回执仍需单独核对。
        if status != "unknown" and (task.status in SENT or task.phone == "submitted"):
            continue
        if status in {"failed", "blocked", "needs_action", "unknown"}:
            result = "failed" if status == "blocked" else status
            yield _Touch(task.channel, result, at, source, operator, task.id, contact)


def _summarize(tasks, drafts, events, touches, contacts, suppressed, recorded, now) -> dict:
    # 同一渠道只返回最近一次结果。历史外发与待核对按全量汇总，避免被后来的失败覆盖。
    touches.sort(key=lambda p: (p.at, p.result == "replied", p.result in {"sent", "submitted"}), reverse=True)
    latest: dict[Channel, dict] = {}
    outbound: dict[str, _Touch] = {}
    unknown: dict[str, _Touch] = {}
    for point in touches:
        if point.channel not in latest:
            latest[point.channel] = point.public()
        if point.result in {"sent", "submitted"}:
            outbound.setdefault(point.channel.value, point)
        elif point.result == "unknown":
            unknown.setdefault(point.channel.value, point)
    last_sent = next(iter(outbound.values()), None)
    last_outbound = last_sent.at if last_sent else None
    last_task = tasks[str(last_sent.task_id)] if last_sent else None
    reply_at = inbound_at = None
    for event in events:
        if event.kind in {EventKind.reply, EventKind.reject, EventKind.unsubscribe}:
            at = event.occurred_at or event.recorded_at
            inbound_at = max(inbound_at or at, at)
            if event.kind == EventKind.reply:
                reply_at = max(reply_at or at, at)
    last_contact = max((at for at in (inbound_at, last_outbound) if at), default=None)
    unanswered = None
    if last_outbound and not suppressed and (not inbound_at or last_outbound > inbound_at):
        unanswered = max(now - last_outbound, timedelta())
    over_3d = unanswered is not None and unanswered > timedelta(hours=72)
    selected_id = last_sent.task_id if last_sent else None
    selected_contact = None
    if suppressed:
        state = "suppressed"
    elif unknown:
        state = "send_unknown"
        selected_id = next(iter(unknown.values())).task_id
    elif reply_at and reply_at == last_contact:
        state = "replied"
        # 回复可能来自另一种联系方式，也可能尚未关联。不要误跳到上一次外发的会话。
        reply = next((p for p in touches if p.result == "replied" and p.at == reply_at), None)
        selected_id = reply.task_id if reply else None
        selected_contact = reply.contact if reply else None
    else:
        active = []
        for task in tasks.values():
            if task.status not in service.OPEN_STATUSES or task.phone == "submitted":
                continue
            at = task.opened_at or task.created_at
            if task.execution_mode == "mobile" and task.phone:
                at = task.phone_at
                if task.phone in {"failed", "needs_action"} and last_outbound and at <= last_outbound:
                    continue
            if task.execution_mode == "gmail" and task.gmail:
                at = task.gmail_at
                if task.gmail in {"failed", "blocked"} and last_outbound and at <= last_outbound:
                    continue
            active.append((at, task))
        if active:
            _, current = max(active, key=lambda x: x[0])
            state = _active_status(current)
            selected_id = current.id
        elif last_task:
            # 有明确的后续安排时尊重计划时间。旧提醒和默认 72 小时都不提前催促。
            plans = [d.follow_up_at for d in drafts if d.queued and d.follow_up_at]
            if last_task.follow_up_at:
                plans.append(last_task.follow_up_at)
            due = max(plans) <= now if plans else over_3d
            state = "follow_due" if due and unanswered is not None else "waiting_reply"
        elif any(t.status == TaskStatus.completed for t in tasks.values()):
            state = "completed"
        elif drafts:
            state = "preparing"
        elif tasks or events or recorded:
            state = "recorded"
        else:
            state = "not_started"
    if selected_id and state != "replied":
        selected = tasks[str(selected_id)]
        contact = contacts.get(str(selected.eligibility_id))
        if contact and contact.channel == selected.channel:
            selected_contact = contact
    return {
        "status": state,
        "last_contact_at": last_contact.isoformat() if last_contact else None,
        "task_id": str(selected_id) if selected_id else None,
        "contact_id": str(selected_contact.id) if selected_contact else None,
        "draft_id": str(drafts[0].id) if drafts else None,
        "contact_selected": bool(drafts and drafts[0].eligibility_id),
        "content_selected": bool(drafts and drafts[0].content_id),
        "touchpoints": list(latest.values()),
        "touched_channels": list(outbound),
        "unknown_channels": list(unknown),
        "last_outbound_at": last_outbound.isoformat() if last_outbound else None,
        "last_reply_at": reply_at.isoformat() if reply_at else None,
        "unanswered_days": unanswered.days if unanswered is not None else None,
        "unanswered_over_3d": over_3d,
    }


def progress(db: Session, identities: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    from app.modules.sales.conversations import event_contact

    if not identities:
        return {}
    now = service.now()
    lead_ids = any_(literal(identities, type_=ARRAY(Uuid)))
    by_task: dict[uuid.UUID, dict] = defaultdict(dict)
    by_draft: dict[uuid.UUID, list[Preparation]] = defaultdict(list)
    by_event: dict[uuid.UUID, list[Event]] = defaultdict(list)
    mail_refs: dict[tuple, set[str]] = defaultdict(set)
    for task in _task_rows(db, lead_ids):
        by_task[task.lead_id][str(task.id)] = task
        if task.gmail_thread_id:
            mail_refs[task.lead_id, task.gmail_thread_id].add(str(task.eligibility_id))
    for draft in db.scalars(
        select(Preparation)
        .options(
            load_only(
                Preparation.lead_id,
                Preparation.eligibility_id,
                Preparation.content_id,
                Preparation.follow_up_at,
                Preparation.queued,
            )
        )
        .where(Preparation.lead_id == lead_ids, Preparation.status == "draft")
        .order_by(Preparation.created_at.desc(), Preparation.id)
    ):
        by_draft[draft.lead_id].append(draft)
    for event in db.scalars(
        select(Event)
        .options(
            load_only(
                Event.lead_id,
                Event.kind,
                Event.channel,
                Event.recorded_by,
                Event.event_key,
                Event.payload,
                Event.recorded_at,
                Event.occurred_at,
            )
        )
        .where(Event.lead_id == lead_ids)
        .order_by(Event.id)
    ):
        by_event[event.lead_id].append(event)
    suppressed = set(
        db.scalars(
            select(Suppression.lead_id).where(
                Suppression.lead_id == lead_ids, Suppression.scope == SuppressionScope.lead
            )
        )
    )
    conversation_refs = {
        (c.lead_id, str(c.id)): str(c.eligibility_id)
        for c in db.execute(
            select(Conversation.lead_id, Conversation.id, Conversation.eligibility_id).where(
                Conversation.lead_id == lead_ids
            )
        )
    }
    recorded = {key[0] for key in conversation_refs}
    # 只加载有任务／事件的门店。同一门店同一渠道内按已有会话规则认领，禁止直接展示事件原文中的地址。
    contacts: dict[uuid.UUID, dict[str, ChannelEligibility]] = defaultdict(dict)
    if by_task or by_event:
        active_ids = any_(literal(list(by_task.keys() | by_event.keys()), type_=ARRAY(Uuid)))
        for contact in db.scalars(
            select(ChannelEligibility)
            .options(load_only(ChannelEligibility.lead_id, ChannelEligibility.channel, ChannelEligibility.contact_ref))
            .where(ChannelEligibility.lead_id == active_ids)
        ):
            contacts[contact.lead_id][str(contact.id)] = contact
    result = {}
    for identity in identities:
        tasks, events, refs = by_task[identity], by_event[identity], contacts[identity]
        touches: list[_Touch] = []
        for task in tasks.values():
            bound = refs.get(str(task.eligibility_id))
            touches.extend(_task_touches(task, bound if bound and task.channel == bound.channel else None))
        for event in events:
            if event.kind != EventKind.reply or not event.channel:
                continue
            key = event_contact(db, event, list(refs.values()), tasks, conversation_refs, mail_refs)
            linked = tasks.get(str((event.payload or {}).get("task_id")))
            linked_id = (
                linked.id if linked and str(linked.eligibility_id) == key and linked.channel == event.channel else None
            )
            touches.append(
                _Touch(
                    event.channel,
                    "replied",
                    event.occurred_at or event.recorded_at,
                    _reply_source(event),
                    event.recorded_by if event.recorded_by != "gmail-sync" else None,
                    linked_id,
                    refs.get(key),
                )
            )
        result[identity] = _summarize(
            tasks, by_draft[identity], events, touches, refs, identity in suppressed, identity in recorded, now
        )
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
