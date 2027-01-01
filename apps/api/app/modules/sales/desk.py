"""工作台和沟通筛选共用同一套规则，按可见客户去重，先筛选后分页。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.gmail.models import EmailDelivery
from app.modules.mobile.models import Execution
from app.modules.outreach.models import OutreachDelivery
from app.modules.sales.inbox import Summary
from app.modules.sales.models import SENT, Channel, ManualTask, Suppression, SuppressionScope, TaskStatus
from app.modules.sales.preparation import Preparation

Focus = Literal["due", "unread", "pending", "mobile", "unknown", "stale", "waiting", "failed"]


def groups(
    db: Session, cache: dict[uuid.UUID, Summary], archived: bool = False, channel: Channel | None = None
) -> dict[str, dict[uuid.UUID, str]]:
    result: dict[str, dict[uuid.UUID, str]] = {key: {} for key in get_args(Focus)}
    if not cache:
        return result
    now = datetime.now(UTC)
    tomorrow = (now.astimezone(ZoneInfo("Asia/Shanghai")) + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    ids = list(cache)
    suppressed = set(
        db.scalars(
            select(Suppression.lead_id).where(Suppression.lead_id.in_(ids), Suppression.scope == SuppressionScope.lead)
        )
    )
    for lid, s in cache.items():
        if s.unread_contact:
            result["unread"][lid] = s.unread_contact

    def visible(lid, key):
        return (key in cache[lid].hidden_contacts) == archived

    drafts = select(Preparation.lead_id, Preparation.eligibility_id, Preparation.follow_up_at).where(
        Preparation.lead_id.in_(ids), Preparation.queued.is_(True), Preparation.status == "draft"
    )
    if channel:
        drafts = drafts.where(Preparation.channel == channel.value)
    for d in db.execute(drafts):
        key = str(d.eligibility_id or "")
        if d.lead_id not in suppressed and visible(d.lead_id, key):
            result["pending"][d.lead_id] = key
            if d.follow_up_at and d.follow_up_at < tomorrow:
                result["due"][d.lead_id] = key

    q = (
        select(
            ManualTask.lead_id,
            ManualTask.eligibility_id,
            ManualTask.status,
            ManualTask.follow_up_at,
            ManualTask.execution_mode,
            ManualTask.sent_at,
            ManualTask.sent_recorded_at,
            Execution.status.label("mobile"),
            Execution.finished_at.label("mobile_finished_at"),
            EmailDelivery.status.label("email"),
            OutreachDelivery.status.label("social"),
        )
        .outerjoin(Execution, Execution.task_id == ManualTask.id)
        .outerjoin(EmailDelivery, EmailDelivery.task_id == ManualTask.id)
        .outerjoin(OutreachDelivery, OutreachDelivery.task_id == ManualTask.id)
        .where(ManualTask.lead_id.in_(ids))
        .order_by(ManualTask.created_at.desc(), ManualTask.id)
    )
    if channel:
        q = q.where(ManualTask.channel == channel)
    seen = set()
    for t in db.execute(q):
        lid, key = t.lead_id, str(t.eligibility_id)
        if not visible(lid, key):
            continue
        if "unknown" in (t.mobile, t.email, t.social):
            result["unknown"][lid] = key
            seen.add((lid, key))
            continue
        if lid in suppressed or (lid, key) in seen or t.status == TaskStatus.cancelled:
            continue
        seen.add((lid, key))
        if t.status in SENT or t.mobile == "submitted":
            sent = t.mobile_finished_at if t.mobile == "submitted" else t.sent_recorded_at or t.sent_at
            incoming = cache[lid].last_incoming.get(key)
            if not sent or (incoming and incoming >= sent):
                continue
            result["waiting"][lid] = key
            if (t.sent_at or sent) <= now - timedelta(days=7):
                result["stale"][lid] = key
        elif t.status in (TaskStatus.pending, TaskStatus.opened, TaskStatus.paused):
            status = {"mobile": t.mobile, "gmail": t.email, "social": t.social}.get(t.execution_mode)
            if status in {"failed", "blocked", "needs_action", "cancelled", "expired"}:
                result["failed"][lid] = key
                if t.execution_mode == "mobile":
                    result["mobile"][lid] = key
            elif status in (None, "preview") and t.status != TaskStatus.paused:
                result["pending"][lid] = key
        else:
            continue
        if t.follow_up_at and t.follow_up_at < tomorrow:
            result["due"][lid] = key
    return result
