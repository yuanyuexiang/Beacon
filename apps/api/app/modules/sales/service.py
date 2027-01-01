"""D8/D9：准入、人工任务、事件与抑制。核心规则：
- 逐条确认绑定当前联系方式与消息，不写入长期准入或代填联系依据。
- 任务创建、打开、记录发送均复核目标、禁联、抑制与审批。仅旧接口直接建任务且无逐条确认时另查原审核。
- 打开只记录打开；记录发送需操作者与实际发生时间；系统不调用任何发送 API。
- 事件按 event_key 幂等；回复→暂停；拒绝/退订→抑制并取消；退信→该渠道联系失效。"""

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.integrations.social_profiles import classify_profile, identity
from app.integrations.website_contacts import normalize_uk_phone
from app.modules.content import service as content_service
from app.modules.content.models import ContentPiece
from app.modules.leads.models import Lead
from app.modules.sales.contact_visibility import (
    PROFILE_REQUIRED,
    contact_issue,
    existing_contact,
    invalid_profile,
    target_issue,
)
from app.modules.sales.models import (
    Channel,
    ChannelEligibility,
    ContactUsable,
    Eligibility,
    Event,
    EventKind,
    ManualTask,
    Suppression,
    SuppressionScope,
    TaskStatus,
)

OPEN_STATUSES = (TaskStatus.pending, TaskStatus.opened, TaskStatus.paused)


class SalesError(ValueError):
    pass


def now() -> datetime:
    return datetime.now(UTC)


# ---------- 准入 ----------


def upsert_eligibility(db: Session, lead_id: uuid.UUID, data: dict, by: str) -> ChannelEligibility:
    db.scalar(select(Lead).where(Lead.id == lead_id).with_for_update())
    if (data.get("rule_version") or "").startswith("ai-admission:"):
        raise SalesError("AI 准入规则版本由系统写入，不能用于人工审核")
    elig = Eligibility(data["eligibility"])
    if elig == Eligibility.allowed and (not (data.get("evidence") or "").strip() or not data.get("rule_version")):
        raise SalesError("eligibility=allowed 必须提供证据与规则版本")
    contact_ref = (data.get("contact_ref") or "").strip() or None
    channel = Channel(data["channel"])
    if invalid_profile(channel, contact_ref):
        raise SalesError(PROFILE_REQUIRED)
    row = existing_contact(db, lead_id, channel, contact_ref)
    if row and row.contact_ref != contact_ref:
        raise SalesError("该社媒账号已记录，请直接在原联系方式上核验与设置")
    if row is None:
        row = ChannelEligibility(lead_id=lead_id, channel=channel, contact_ref=contact_ref)
        db.add(row)
    row.contact_source = data.get("contact_source")
    row.contact_collected_at = data.get("contact_collected_at")
    row.contact_usable = ContactUsable(data.get("contact_usable") or "unknown")
    row.eligibility = elig
    row.rule_version = data.get("rule_version")
    row.evidence = data.get("evidence")
    row.review_due_at = data.get("review_due_at")
    row.reviewed_by = by
    row.reviewed_at = now()
    db.commit()
    db.refresh(row)
    return row


def uk_phone_ref(value: str) -> str | None:
    """仅处理纯号码写法，不抽取社媒主页、邮箱等联系值里的数字。"""
    return normalize_uk_phone(value) if re.fullmatch(r"\+?[0-9\s().-]+", value.strip()) else None


def is_suppressed(db: Session, lead_id: uuid.UUID, contact_ref: str | None) -> Suppression | None:
    conds = [(Suppression.scope == SuppressionScope.lead) & (Suppression.lead_id == lead_id)]
    if contact_ref:
        value = contact_ref.strip()
        match = Suppression.contact_ref == value
        if "@" in value and "://" not in value:
            match = func.lower(func.trim(Suppression.contact_ref)) == value.lower()
        elif phone := uk_phone_ref(value):
            # 历史拒收可能保留本地格式。只去电话排版符，既不混入数字主页 ID，也不额外逐条查询。
            compact = func.translate(Suppression.contact_ref, " ().-\t\n\r\u00a0\u202f", "")
            aliases = [prefix + phone[3:] for prefix in ("0", "+44", "0044", "44", "+440", "00440", "440")]
            match = or_(match, compact.in_(aliases))
        conds.append((Suppression.scope == SuppressionScope.contact) & match)
    direct = db.scalar(select(Suppression).where(or_(*conds)).limit(1))
    if direct or not contact_ref or not classify_profile(contact_ref):
        return direct
    # 既有抑制记录保存原地址，包含移动域、跟踪参数、数字主页和 profile.php 等写法。
    key = identity("other_social", contact_ref)
    query = select(Suppression).where(
        Suppression.scope == SuppressionScope.contact, Suppression.contact_ref.contains("://")
    )
    # 通常只需比较带同一账号名或 ID 的少量地址。保留可能经转义的原始链接。
    name = key.rsplit("/", 1)[-1]
    if "%" not in name:
        query = query.where(
            or_(Suppression.contact_ref.icontains(name, autoescape=True), Suppression.contact_ref.contains("%"))
        )
    return next((s for s in db.scalars(query) if identity("other_social", s.contact_ref or "") == key), None)


def recipient_confirmed(db: Session, elig: ChannelEligibility, piece: ContentPiece, *, existing_task: bool) -> bool:
    from app.modules.content.models import Approval, ApprovalDecision
    from app.modules.content.service import RECIPIENT_CONFIRMED

    latest = select(Approval).where(Approval.content_id == piece.id).order_by(Approval.decided_at.desc()).limit(1)
    approval = db.scalar(latest)
    if (
        not approval
        or approval.decision != ApprovalDecision.approved
        or not (approval.note or "").startswith(RECIPIENT_CONFIRMED)
    ):
        return False
    prefix = f"{RECIPIENT_CONFIRMED}{elig.id}:"
    if existing_task and not (approval.note or "").startswith(prefix):
        # 通用文案可由不同联系人分别确认。仅查当前联系人最近一次确认，不能越过拒绝或版本变化。
        approval = db.scalar(
            latest.where(
                or_(
                    Approval.note.startswith(prefix),
                    Approval.decision != ApprovalDecision.approved,
                    Approval.content_hash != piece.content_hash,
                )
            )
        )
        if not approval or approval.decision != ApprovalDecision.approved:
            raise SalesError("收件人或消息已变化，请重新预览确认")
    if approval.content_hash != piece.content_hash or approval.note != f"{prefix}{elig.contact_ref}":
        raise SalesError("收件人或消息已变化，请重新预览确认")
    return True


def _check_legacy_creation(db: Session, elig: ChannelEligibility, content: ContentPiece) -> None:
    """仅用于直接建任务的旧接口。没有收件人预览时，不把普通文案审批当作本次触达确认。"""
    from app.modules.sales import channel_conditions

    if elig.conditions:
        gaps = channel_conditions.missing(elig.channel.value, elig.conditions)
        gaps += channel_conditions.content_missing(elig.conditions, str(content.id), content.content_hash)
        if gaps:
            raise SalesError("；".join(gaps))
    if elig.eligibility != Eligibility.allowed:
        raise SalesError("请先在消息预览中确认收件人和内容")
    if (elig.rule_version or "").startswith("ai-admission:"):
        from app.modules.sales import admission

        lead = db.get(Lead, elig.lead_id)
        why = admission.stale_reason(db, lead, elig) if lead else "门店不存在"
        if why:
            raise SalesError(why)
        spec = content.spec or {}
        body = content.body_text or ""
        if any(
            not isinstance(spec.get(key), str) or not spec[key].strip() or spec[key].strip() not in body
            for key in ("sender_identity", "opt_out_text")
        ):
            raise SalesError("自动准入邮件仍需明确的发送身份与退出说明")
    if elig.review_due_at and elig.review_due_at < now():
        raise SalesError("旧审核已到期，请在消息预览中确认收件人和内容")


def check_can_contact(
    db: Session, elig: ChannelEligibility, content: ContentPiece, *, task: ManualTask | None = None
) -> None:
    """新建、预览、执行和人工回填共用目标、内容审批、归属及拒收检查。"""
    if (elig.rule_version or "").startswith("ai-admission:"):
        db.scalar(
            select(Lead).where(Lead.id == elig.lead_id).with_for_update().execution_options(populate_existing=True)
        )
        db.refresh(elig)
    if elig.lead_id != content.lead_id:
        raise SalesError("准入记录与内容不属于同一线索")
    if issue := target_issue(db, elig) or contact_issue(elig):
        raise SalesError(issue)
    if (content.spec or {}).get("channel") and (content.spec or {})["channel"] != elig.channel.value:
        raise SalesError("消息生成渠道与所选联系方式不一致，请为当前渠道重新起草")
    if (content.spec or {}).get("recipient_id") and (content.spec or {})["recipient_id"] != str(elig.id):
        raise SalesError("消息面向的联系人已变化，请为当前联系人重新起草")
    if task is not None and (
        task.lead_id != elig.lead_id
        or task.channel != elig.channel
        or task.eligibility_id != elig.id
        or task.content_id != content.id
        or task.content_hash != content.content_hash
    ):
        raise SalesError("任务的收件人、渠道或消息已变化，请重新预览确认")
    # 已建任务不再以旧核验记录为门槛。手机和 Gmail 仍会另行比对本次确认的完整快照。
    confirmed = recipient_confirmed(db, elig, content, existing_task=task is not None)
    if task is None and not confirmed:
        _check_legacy_creation(db, elig, content)
    ok, why = content_service.approval_valid(db, content)
    if not ok:
        raise SalesError(f"内容审批无效：{why}")
    sup = is_suppressed(db, elig.lead_id, elig.contact_ref)
    if sup is not None:
        raise SalesError(f"已在抑制名单（{sup.reason}，{sup.created_at:%Y-%m-%d}）")


# ---------- 任务 ----------


def create_task(
    db: Session, lead_id: uuid.UUID, eligibility_id: uuid.UUID, content_id: uuid.UUID, by: str, *, commit: bool = True
) -> ManualTask:
    lead = db.scalar(select(Lead).where(Lead.id == lead_id).with_for_update())
    if lead is None:
        raise SalesError("门店不存在或无访问权限")
    elig = db.get(ChannelEligibility, eligibility_id)
    content = db.get(ContentPiece, content_id)
    if elig is None or content is None or elig.lead_id != lead_id:
        raise SalesError("准入记录或内容不存在，或不属于该线索")
    check_can_contact(db, elig, content)
    dup = db.scalar(
        select(ManualTask).where(
            ManualTask.lead_id == lead_id,
            ManualTask.eligibility_id == elig.id,
            ManualTask.content_id == content.id,
            ManualTask.status.in_(OPEN_STATUSES),
        )
    )
    if dup is not None:
        raise SalesError("同一准入与内容已有未完成任务")
    t = ManualTask(
        lead_id=lead_id,
        channel=elig.channel,
        eligibility_id=elig.id,
        content_id=content.id,
        content_hash=content.content_hash,
        status=TaskStatus.pending,
        created_by=by,
        assigned_to=lead.assigned_to or by,
    )
    db.add(t)
    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(t)
    return t


def check_member_owner(db: Session, lead_id: uuid.UUID, username: str | None) -> None:
    from app.core.models import Operator

    member = db.scalar(select(Operator).where(Operator.username == username))
    lead = db.scalar(select(Lead).where(Lead.id == lead_id))
    if member and (not member.is_active or member.role not in {"admin", "director", "member"}):
        raise SalesError("负责人已停用或无业务权限，请重新分配")
    if not lead or (member and member.role == "member" and lead.assigned_to != username):
        raise SalesError("任务负责人已无门店权限，请由销售总监重新分配")


def check_task_owner(db: Session, task: ManualTask) -> None:
    check_member_owner(db, task.lead_id, task.assigned_to or task.created_by)


def _recheck_or_pause(db: Session, t: ManualTask) -> None:
    elig = db.get(ChannelEligibility, t.eligibility_id)
    content = db.get(ContentPiece, t.content_id)
    assert elig is not None and content is not None
    try:
        check_task_owner(db, t)
        check_can_contact(db, elig, content, task=t)
    except SalesError as e:
        t.status = TaskStatus.paused
        t.status_reason = f"复核未通过：{e}"
        db.commit()
        raise


def open_task(db: Session, t: ManualTask, by: str) -> ManualTask:
    db.scalar(select(Lead).where(Lead.id == t.lead_id).with_for_update())
    db.refresh(t, with_for_update=True)
    check_gmail_in_flight(db, t)
    if t.status not in (TaskStatus.pending, TaskStatus.opened):
        raise SalesError(f"任务状态为 {t.status}，不能打开")
    _recheck_or_pause(db, t)
    t.status = TaskStatus.opened
    t.opened_at = t.opened_at or now()
    t.opened_by = by
    db.commit()
    db.refresh(t)
    return t


def check_gmail_in_flight(db: Session, t: ManualTask) -> None:
    if t.channel == Channel.email:
        from app.modules.mobile import mail

        contact = db.get(ChannelEligibility, t.eligibility_id)
        piece = db.get(ContentPiece, t.content_id)
        if contact and piece and mail.duplicate(db, contact.contact_ref or "", piece.body_text or "", t.id):
            raise SalesError("该邮箱有相同的在途或待核对邮件，请先核实原邮件")
    from app.modules.mobile.models import Execution

    mobile = db.scalar(select(Execution).where(Execution.task_id == t.id))
    if mobile and mobile.status == "submitted":
        raise SalesError("邮件已提交发送，不能取消或重复执行。如需跟进，请另写新消息")
    if mobile and mobile.status in {"queued", "claimed", "sending", "unknown", "sent"}:
        raise SalesError("已有手机执行记录，请先在手机执行面板核对或取消")
    check_other_than_mobile_in_flight(db, t)


def check_other_than_mobile_in_flight(db: Session, t: ManualTask) -> None:
    """手机执行前确认同一任务没有邮件或历史社媒发送在途／结果未知，避免两种方式各发一次。"""
    from app.modules.gmail.models import EmailDelivery
    from app.modules.outreach.models import OutreachDelivery

    social = db.scalar(select(OutreachDelivery).where(OutreachDelivery.task_id == t.id))
    if social and social.status in {"ready", "queued", "sending", "unknown", "sent"}:
        raise SalesError("已有社媒消息排队、发送中或结果待确认；请在社媒记录中处理")

    row = db.scalar(select(EmailDelivery).where(EmailDelivery.task_id == t.id))
    if row and row.status in {"ready", "queued", "queued_paused", "sending", "unknown", "sent"}:
        raise SalesError("已有 Gmail 邮件排队、发送中或结果待确认；请在邮件记录中处理")


def record_sent(db: Session, t: ManualTask, sent_at: datetime, by: str, notes: str | None) -> ManualTask:
    db.scalar(select(Lead).where(Lead.id == t.lead_id).with_for_update())
    db.refresh(t, with_for_update=True)
    check_gmail_in_flight(db, t)
    if t.status != TaskStatus.opened:
        raise SalesError(f"任务状态为 {t.status}，只有已打开的任务可记录发送")
    if sent_at > now():
        raise SalesError("发送时间不能晚于现在")
    _recheck_or_pause(db, t)
    t.status = TaskStatus.sent_manual
    t.sent_at = sent_at
    t.sent_recorded_at = now()
    t.sent_by = by
    t.notes = notes
    db.commit()
    db.refresh(t)
    return t


def cancel_task(db: Session, t: ManualTask, reason: str) -> ManualTask:
    db.scalar(select(Lead).where(Lead.id == t.lead_id).with_for_update())
    db.refresh(t, with_for_update=True)
    check_gmail_in_flight(db, t)
    if t.status in (TaskStatus.sent_manual, TaskStatus.sent_email, TaskStatus.sent_social):
        raise SalesError("已记录发送的任务不能取消")
    t.status = TaskStatus.cancelled
    t.status_reason = reason
    db.commit()
    db.refresh(t)
    return t


def resume_task(db: Session, t: ManualTask, by: str, reason: str) -> ManualTask:
    """暂停后由负责人明确决定恢复；恢复时重新复核。"""
    db.scalar(select(Lead).where(Lead.id == t.lead_id).with_for_update())
    db.refresh(t, with_for_update=True)
    if t.status != TaskStatus.paused:
        raise SalesError("只有暂停的任务可恢复")
    t.status = TaskStatus.pending
    t.status_reason = f"恢复：{reason}（{by}）"
    db.commit()
    _recheck_or_pause(db, t)
    db.refresh(t)
    return t


# ---------- 事件与抑制 ----------


def record_event(db: Session, lead_id: uuid.UUID, data: dict, by: str, *, strict: bool = False) -> tuple[Event, bool]:
    """strict 用于人工录入：同键不同内容视为冲突。自动同步（Gmail、手机通知）同键只记一次，
    同一回复可能出现在同一线程的多封已发邮件下，不能因关联任务不同而中断同步。"""
    db.scalar(select(Lead).where(Lead.id == lead_id).with_for_update())
    existing = db.scalar(select(Event).where(Event.event_key == data["event_key"]))
    kind = EventKind(data["kind"])
    channel = Channel(data["channel"]) if data.get("channel") else None
    if existing is not None:
        if existing.lead_id != lead_id:
            raise SalesError("事件键已用于其他客户，请重新生成事件键")
        # 同键同内容是重试，直接复用；人工录入时同键不同内容（如改成退订）不能被静默当成重复。
        if strict and (
            existing.occurred_at != data.get("occurred_at")
            or existing.kind != kind
            or existing.channel != channel
            or (existing.payload or {}) != (data.get("payload") or {})
        ):
            raise SalesError("事件键已用于不同的事件内容，请刷新后重新记录")
        return existing, False
    ev = Event(
        lead_id=lead_id,
        channel=channel,
        event_key=data["event_key"],
        kind=kind,
        occurred_at=data.get("occurred_at"),
        recorded_at=now(),
        recorded_by=by,
        payload=data.get("payload") or {},
        actions=[],
    )
    db.add(ev)
    db.flush()
    actions: list[dict] = []
    open_tasks = db.scalars(
        select(ManualTask).where(ManualTask.lead_id == lead_id, ManualTask.status.in_(OPEN_STATUSES))
    ).all()
    if kind == EventKind.reply:
        # 客户任一联系方式回复后，同一门店所有待发任务都暂停，由负责人核对后再决定（2026-12-02 用户决定）。
        for t in open_tasks:
            if t.status != TaskStatus.paused:
                t.status, t.status_reason = TaskStatus.paused, f"收到人工回复（事件 {ev.event_key}），等待负责人决定"
                actions.append({"action": "pause_task", "task_id": str(t.id)})
    elif kind in (EventKind.reject, EventKind.unsubscribe):
        sup = Suppression(
            lead_id=lead_id,
            scope=SuppressionScope.lead,
            reason=kind.value,
            source_event_id=ev.id,
            created_at=now(),
            created_by=by,
        )
        db.add(sup)
        actions.append({"action": "suppress_lead", "reason": kind.value})
        cref = (ev.payload or {}).get("contact_ref")
        if cref:
            db.add(
                Suppression(
                    lead_id=lead_id,
                    scope=SuppressionScope.contact,
                    contact_ref=cref,
                    reason=kind.value,
                    source_event_id=ev.id,
                    created_at=now(),
                    created_by=by,
                )
            )
            actions.append({"action": "suppress_contact", "contact_ref": cref})
        for t in open_tasks:
            t.status, t.status_reason = TaskStatus.cancelled, f"{kind.value}（事件 {ev.event_key}）"
            actions.append({"action": "cancel_task", "task_id": str(t.id)})
    elif kind == EventKind.bounce:
        cref = (ev.payload or {}).get("contact_ref")
        q = select(ChannelEligibility).where(ChannelEligibility.lead_id == lead_id)
        if channel:
            q = q.where(ChannelEligibility.channel == channel)
        if contact_id := (ev.payload or {}).get("eligibility_id"):
            try:
                q = q.where(ChannelEligibility.id == uuid.UUID(str(contact_id)))
            except ValueError as exc:
                raise SalesError("退信联系记录标识无效") from exc
        elif isinstance(cref, str) and cref.strip():
            if channel == Channel.email:
                q = q.where(func.lower(func.trim(ChannelEligibility.contact_ref)) == cref.strip().lower())
            else:
                q = q.where(ChannelEligibility.contact_ref == cref)
        elif task_id := (ev.payload or {}).get("task_id"):
            try:
                q = q.where(
                    ChannelEligibility.id.in_(
                        select(ManualTask.eligibility_id).where(
                            ManualTask.lead_id == lead_id, ManualTask.id == uuid.UUID(str(task_id))
                        )
                    )
                )
            except ValueError as exc:
                raise SalesError("退信任务标识无效") from exc
        else:
            # 老记录可能只标记渠道。存在多个候选时不能批量判无效。
            unique = list(db.scalars(q.with_only_columns(ChannelEligibility.id).limit(2)))
            q = q.where(ChannelEligibility.id.in_(unique if channel and len(unique) == 1 else []))
        invalid = set()
        for e in db.scalars(q).all():
            invalid.add(e.id)
            e.contact_usable = ContactUsable.invalid
            actions.append({"action": "contact_invalid", "eligibility_id": str(e.id)})
        for t in open_tasks:
            if t.eligibility_id in invalid:
                t.status, t.status_reason = TaskStatus.cancelled, f"退信/无效（事件 {ev.event_key}）"
                actions.append({"action": "cancel_task", "task_id": str(t.id)})
    ev.actions = actions
    db.commit()
    db.refresh(ev)
    return ev, True
