"""批量读取会话列表。列表只取文字预览，不加载附件、手机截图或完整发送快照。"""

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, load_only

from app.core.models import AuditLog, Operator
from app.modules.content.models import ContentPiece
from app.modules.gmail.models import EmailDelivery
from app.modules.mobile.models import Execution
from app.modules.outreach.models import Conversation, OutreachDelivery
from app.modules.sales.models import Channel, ChannelEligibility, Event, EventKind, ManualTask, TaskStatus
from app.modules.sales.preparation import ConversationRead


@dataclass
class Summary:
    archived: bool = False
    visible: bool = False
    unread: int = 0
    last_message: str = "尚未发送消息"
    last_at: datetime | None = None
    order: tuple = ()
    unread_contact: str | None = None
    hidden_contacts: set[str] = field(default_factory=set)
    last_incoming: dict[str, datetime] = field(default_factory=dict)


@dataclass
class Thread:
    channel: Channel | None = None
    incoming: str = ""
    messages: list[tuple] = field(default_factory=list)


def summaries(
    db: Session, ids: list[uuid.UUID], op: Operator, *, archived: bool = False, channel: Channel | None = None
) -> dict[uuid.UUID, Summary]:
    from app.modules.sales.conversations import event_contact

    if not ids:
        return {}
    threads: dict[tuple[uuid.UUID, str], Thread] = defaultdict(Thread)
    contacts: dict[uuid.UUID, list[ChannelEligibility]] = defaultdict(list)
    tasks: dict[uuid.UUID, dict] = defaultdict(dict)
    for contact in db.scalars(
        select(ChannelEligibility)
        .where(ChannelEligibility.lead_id.in_(ids))
        .options(load_only(ChannelEligibility.lead_id, ChannelEligibility.channel, ChannelEligibility.contact_ref))
    ):
        contacts[contact.lead_id].append(contact)
        threads[contact.lead_id, str(contact.id)].channel = contact.channel
    read = {
        (r.lead_id, r.contact_key): r.read_through
        for r in db.execute(
            select(ConversationRead.lead_id, ConversationRead.contact_key, ConversationRead.read_through).where(
                ConversationRead.lead_id.in_(ids), ConversationRead.operator == op.username
            )
        )
    }
    controls = db.execute(
        select(AuditLog.entity_id, AuditLog.action, AuditLog.operator_id, AuditLog.after).where(
            AuditLog.entity == "lead",
            AuditLog.entity_id.in_([str(i) for i in ids]),
            AuditLog.action.in_(["conversation_archive", "conversation_message_deleted"]),
        )
    )
    deleted = set()
    archives: dict[tuple[uuid.UUID, str], dict] = {}
    for row in controls:
        lid = uuid.UUID(row.entity_id)
        data = row.after or {}
        if row.action == "conversation_message_deleted":
            deleted.add((lid, data.get("message_id")))
        elif row.operator_id == op.id:
            key = (lid, data.get("contact_key", ""))
            if data.get("changed_at", "") >= archives.get(key, {}).get("changed_at", ""):
                archives[key] = data
    body = func.coalesce(
        case((ManualTask.execution_mode == "mobile", Execution.snapshot["body"].astext)),
        case(
            (
                (ManualTask.execution_mode == "social") | (ManualTask.status == TaskStatus.sent_social),
                OutreachDelivery.payload["text"].astext,
            )
        ),
        case(
            (
                (ManualTask.execution_mode == "gmail") | (ManualTask.status == TaskStatus.sent_email),
                EmailDelivery.payload["body"].astext,
            )
        ),
        ContentPiece.body_text,
        ManualTask.notes,
        "消息内容未留存",
    )
    q = (
        select(
            ManualTask.id,
            ManualTask.lead_id,
            ManualTask.eligibility_id,
            EmailDelivery.gmail_thread_id,
            ManualTask.created_at,
            case((Execution.status == "submitted", Execution.finished_at), else_=ManualTask.sent_at).label(
                "outbound_at"
            ),
            func.left(body, 180).label("body"),
        )
        .join(ContentPiece, ContentPiece.id == ManualTask.content_id)
        .outerjoin(EmailDelivery, EmailDelivery.task_id == ManualTask.id)
        .outerjoin(Execution, Execution.task_id == ManualTask.id)
        .outerjoin(OutreachDelivery, OutreachDelivery.task_id == ManualTask.id)
        .where(ManualTask.lead_id.in_(ids))
    )
    for task in db.execute(q):
        tasks[task.lead_id][str(task.id)] = task
        message_id = "task:" + str(task.id)
        if (task.lead_id, message_id) not in deleted:
            threads[task.lead_id, str(task.eligibility_id)].messages.append(
                (task.created_at, message_id, task.outbound_at or task.created_at, task.body, False)
            )
    conversation_refs = {
        (c.lead_id, str(c.id)): str(c.eligibility_id)
        for c in db.execute(
            select(Conversation.id, Conversation.lead_id, Conversation.eligibility_id).where(
                Conversation.lead_id.in_(ids)
            )
        )
    }
    mail_refs: dict[tuple, set[str]] = defaultdict(set)
    for lid, entries in tasks.items():
        for entry in entries.values():
            if entry.gmail_thread_id:
                mail_refs[lid, entry.gmail_thread_id].add(str(entry.eligibility_id))
    for ev in db.scalars(
        select(Event)
        .where(Event.lead_id.in_(ids))
        .options(
            load_only(Event.lead_id, Event.channel, Event.kind, Event.payload, Event.occurred_at, Event.recorded_at)
        )
    ):
        contact_key = event_contact(db, ev, contacts[ev.lead_id], tasks[ev.lead_id], conversation_refs, mail_refs)
        if channel and contact_key == "unlinked" and ev.channel != channel:
            continue
        thread = threads[ev.lead_id, contact_key]
        if channel and contact_key == "unlinked":
            thread.channel = channel
        incoming = ev.kind != EventKind.note
        if incoming:
            thread.incoming = max(thread.incoming, ev.recorded_at.isoformat())
        message_id = "event:" + str(ev.id)
        if (ev.lead_id, message_id) not in deleted:
            payload = ev.payload or {}
            text = str(payload.get("summary") or payload.get("intent") or ev.kind.value)
            thread.messages.append((ev.recorded_at, message_id, ev.occurred_at or ev.recorded_at, text[:180], incoming))
    result = {i: Summary() for i in ids}
    for key, thread in threads.items():
        if channel and thread.channel != channel:
            continue
        summary = result[key[0]]
        state = archives.get(key, {})
        hidden = bool(state.get("archived")) and thread.incoming <= state.get("incoming_through", "")
        if hidden:
            summary.hidden_contacts.add(key[1])
        if thread.incoming:
            summary.last_incoming[key[1]] = datetime.fromisoformat(thread.incoming)
        summary.archived |= hidden
        summary.visible |= bool(thread.messages) and not hidden
        if hidden != archived:
            continue
        for arrived, message_id, at, preview, incoming in thread.messages:
            if incoming and (key not in read or arrived > read[key]):
                summary.unread += 1
                summary.unread_contact = key[1]
            if (arrived, message_id) > summary.order:
                summary.order = (arrived, message_id)
                summary.last_at, summary.last_message = at, preview
    return result


def revision(db: Session, op: Operator) -> str:
    """只返回可见数据的变更标记。一次查询，不读取全文、附件或其他用户已读状态。"""
    from hashlib import sha256

    from sqlalchemy import String, cast

    from app.modules.leads.models import Lead
    from app.modules.sales.preparation import Preparation

    def stamp(column, *scope):
        return select(func.concat(func.count(), "/", func.max(column))).where(*scope).scalar_subquery()

    tasks = select(ManualTask.id)
    leads = select(cast(Lead.id, String))
    row = db.execute(
        select(
            stamp(Lead.updated_at),
            stamp(ManualTask.updated_at),
            stamp(Preparation.updated_at),
            stamp(Event.recorded_at),
            stamp(ChannelEligibility.updated_at),
            stamp(EmailDelivery.updated_at, EmailDelivery.task_id.in_(tasks)),
            stamp(Execution.updated_at),
            stamp(OutreachDelivery.updated_at, OutreachDelivery.task_id.in_(tasks)),
            stamp(ConversationRead.read_through, ConversationRead.operator == op.username),
            stamp(
                AuditLog.at,
                AuditLog.entity == "lead",
                AuditLog.entity_id.in_(leads),
                (AuditLog.action == "conversation_message_deleted")
                | ((AuditLog.action == "conversation_archive") & (AuditLog.operator_id == op.id)),
            ),
        )
    ).one()
    return sha256(str(tuple(row)).encode()).hexdigest()
