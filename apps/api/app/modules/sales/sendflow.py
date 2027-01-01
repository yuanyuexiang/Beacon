"""One explicit final confirmation; existing delivery workers remain responsible for sending."""

import hashlib
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core import audit
from app.core.auth import current_operator, may_send
from app.core.db import get_db
from app.core.models import Operator
from app.modules.content import service as content
from app.modules.content.models import ApprovalDecision, ContentKind, ContentPiece, ContentStatus
from app.modules.gmail import client as gmail_client
from app.modules.gmail import service as gmail
from app.modules.mobile import mail
from app.modules.mobile import routes as mobile
from app.modules.mobile.models import Execution
from app.modules.sales import service, workbench
from app.modules.sales.models import ChannelEligibility
from app.modules.sales.preparation import Preparation

router = APIRouter(prefix="/communication/drafts", tags=["communication"])


def load(db: Session, identity: uuid.UUID, lock: bool = False) -> Preparation:
    d = db.get(Preparation, identity)
    if not d:
        raise HTTPException(404, "草稿不存在")
    workbench.lead_or_404(db, d.lead_id, lock=lock)
    db.refresh(d)
    return d


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content_id: uuid.UUID | None = None
    body_text: str = Field(min_length=1, max_length=20000)
    subject: str = Field(default="", max_length=200)


@router.put("/{identity}/message")
def save_message(
    identity: uuid.UUID, body: MessageIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    d = load(db, identity, True)
    if d.status != "draft" or d.content_id != body.content_id:
        raise HTTPException(409, "消息版本已变化，请刷新后核对；你的编辑尚未覆盖新版本")
    piece = db.get(ContentPiece, d.content_id) if d.content_id else None
    if piece is None:
        lead = workbench.lead_or_404(db, d.lead_id)
        spec = {
            "mode": "menu_inquiry",
            "channel": d.channel,
            "recipient_id": str(d.eligibility_id),
            "subject": body.subject,
            "cited_issue_indexes": [],
            "conversation_draft_id": str(d.id),
        }
        if "\n" in body.subject or "\r" in body.subject:
            raise HTTPException(422, "邮件主题必须为单行")
        try:
            content.check_inquiry(body.body_text)
        except content.ContentError as exc:
            raise HTTPException(409, str(exc)) from None
        version = (
            db.scalar(
                select(func.max(ContentPiece.version)).where(
                    ContentPiece.lead_id == d.lead_id, ContentPiece.kind == ContentKind.message_short
                )
            )
            or 0
        ) + 1
        piece = ContentPiece(
            lead_id=d.lead_id,
            kind=ContentKind.message_short,
            version=version,
            engine="human",
            template_name=content.INQUIRY_TEMPLATE,
            spec=spec,
            body_text=body.body_text,
            content_hash=hashlib.sha256(
                json.dumps({"body": body.body_text, "spec": spec}, sort_keys=True).encode()
            ).hexdigest(),
            source_hash=content.inquiry_source(lead),
            status=ContentStatus.draft,
            created_by=op.username,
        )
        db.add(piece)
        db.flush()
        d.content_id = piece.id
        db.commit()
    if piece.body_text != body.body_text or (piece.spec or {}).get("subject", "") != body.subject:
        try:
            revised = content.revise_message(db, piece, body.body_text, op.username, body.subject, commit=False)
        except content.ContentError as exc:
            raise HTTPException(409, str(exc)) from None
        d.content_id = revised.id
        audit.record(db, op, "autosave_message", "communication_draft", d.id, after={"content_id": str(revised.id)})
        db.commit()
    return workbench.draft_public(db, d)


class MobileChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: uuid.UUID | None = None
    action: str = Field(default="direct_message", max_length=32)


def snapshot(db: Session, d: Preparation, choice: MobileChoice | None = None, op: Operator | None = None) -> dict:
    gaps = workbench.assess(db, d)
    piece = db.get(ContentPiece, d.content_id) if d.content_id else None
    contact = db.get(ChannelEligibility, d.eligibility_id) if d.eligibility_id else None
    if piece:
        draft_key = (piece.spec or {}).get("conversation_draft_id")
        newer = db.scalars(
            select(ContentPiece).where(
                ContentPiece.lead_id == piece.lead_id,
                ContentPiece.kind == piece.kind,
                ContentPiece.version > piece.version,
            )
        )
        if any((p.spec or {}).get("conversation_draft_id") == draft_key for p in newer):
            gaps.append("已有更新的消息，请选择最新版本")
    if d.channel != "phone" and piece and not (piece.body_text or "").strip():
        gaps.append("请先起草消息")
    sender, recipient = "", contact.contact_ref if contact else None
    if d.channel == "email" and piece and not (piece.spec or {}).get("subject", "").strip():
        gaps.append("请填写邮件主题")
    if d.channel == "email" and d.execution_mode == "mobile" and not (choice and choice.device_id):
        gaps.append(mail.OWN_DEVICE_REQUIRED)
    if (
        d.channel == "email"
        and contact
        and piece
        and d.execution_mode != "mobile"
        and mail.duplicate(db, contact.contact_ref or "", piece.body_text or "")
    ):
        gaps.append("已有相同的在途或待核对邮件，请先核实原邮件")
    if d.execution_mode == "gmail" and op and mail.binding(db, op.username):
        gaps.append("已启用个人邮箱，请切换到手机邮件并重新预览")
    elif d.execution_mode == "gmail":
        try:
            status = gmail_client.call("GET", "/auth/status")
            sender = status.get("email", "")
            if not status.get("connected") or not status.get("send_authorized") or not sender:
                gaps.append("请先连接 Gmail 发件邮箱")
        except gmail_client.GmailServiceError:
            gaps.append("Gmail 服务暂不可用，请稍后重试")
    elif d.execution_mode == "social":
        gaps.append(workbench.META_RETIRED)
    mobile_context: dict | None = None
    if choice and choice.device_id and d.execution_mode != "mobile":
        gaps.append("当前执行方式不是手机执行，请重新预览")
    if d.execution_mode == "mobile" and choice and choice.device_id and op and contact and piece:
        try:
            device = mobile.operator_device(db, choice.device_id, op)
            mobile_context = {
                "device_id": str(device.id),
                "device_label": device.label,
                "payload": mobile.destination_payload(
                    db,
                    d.lead_id,
                    d.channel,
                    contact.contact_ref,
                    piece,
                    device,
                    # 未指定任务负责人时，确认人将成为新任务的创建人。
                    d.assigned_to or op.username,
                    op.username,
                    choice.action,
                ),
            }
            if d.channel == "email":
                sender = mobile_context["payload"]["sender"]
        except HTTPException as exc:
            gaps.append(str(exc.detail))
    payload = {
        "draft_id": str(d.id),
        "content_id": str(d.content_id),
        "content_hash": piece.content_hash if piece else "",
        "contact_id": str(d.eligibility_id),
        "to": recipient,
        "subject": (piece.spec or {}).get("subject", "") if piece else "",
        "body": piece.body_text if piece else "",
        "mode": d.execution_mode,
        "from": sender,
        **({"mobile_context": mobile_context} if choice and choice.device_id else {}),
        "assigned_to": d.assigned_to,
        "follow_up_at": d.follow_up_at.isoformat() if d.follow_up_at else None,
    }
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"payload": payload, "preview_hash": fingerprint, "issues": list(dict.fromkeys(gaps))}


@router.post("/{identity}/preview")
def preview(
    identity: uuid.UUID,
    body: MobileChoice | None = None,
    db: Session = Depends(get_db),
    op: Operator = Depends(current_operator),
):
    d = load(db, identity)
    if d.status != "draft":
        raise HTTPException(409, "已生成沟通记录，请查看发送状态")
    return snapshot(db, d, body, op)


class ConfirmIn(MobileChoice):
    model_config = ConfigDict(extra="forbid")
    preview_hash: str = Field(min_length=64, max_length=64)
    confirmed: bool


@router.post("/{identity}/confirm")
def confirm(
    identity: uuid.UUID, body: ConfirmIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    if not body.confirmed or not may_send(db, op.username):
        raise HTTPException(403, "请由有权限的用户确认完整消息")
    # Mobile executors take the device lock before the lead lock.
    if body.device_id:
        mobile.lock(db)
    # Same lock ordering as the Gmail worker, before the per-lead lock.
    initial = load(db, identity)
    initial_mode = initial.execution_mode
    db.execute(text(f"select pg_advisory_xact_lock({gmail.LOCK_KEY})"))
    d = load(db, identity, True)
    if d.execution_mode != initial_mode:
        raise HTTPException(409, "执行方式已变化，请重新预览")
    if d.task_id:
        return {
            "task_id": str(d.task_id),
            "status": "existing",
            "message": "已有沟通记录，请查看实际结果，不会重复发送",
        }
    if d.status != "draft":
        raise HTTPException(409, "草稿已结束")
    if d.purpose != "message" and any(
        t.channel.value == d.channel
        and workbench.same_recipient(db, t, d.eligibility_id)
        and (t.status in service.OPEN_STATUSES or (d.purpose == "initial" and t.status in workbench.SENT))
        for t in workbench.tasks_for(db, d.lead_id)
    ):
        raise HTTPException(409, "该收件人已有沟通任务，请查看记录，避免重复联系")
    check = snapshot(db, d, body, op)
    for issue in (mail.APP_UNSUPPORTED, mail.THUNDERBIRD_UNAVAILABLE):
        if issue in check["issues"]:
            raise HTTPException(409, issue)
    if check["preview_hash"] != body.preview_hash:
        raise HTTPException(409, "收件人、消息或发送账号已变化，请重新预览")
    if check["issues"]:
        raise HTTPException(409, "；".join(check["issues"]))
    piece = db.get(ContentPiece, d.content_id)
    assert piece is not None and d.eligibility_id is not None
    try:
        recipient = db.get(ChannelEligibility, d.eligibility_id)
        note = (
            f"{content.RECIPIENT_CONFIRMED}{recipient.id}:{recipient.contact_ref}"
            if recipient
            else "用户确认完整发送预览"
        )
        content.decide(db, piece, ApprovalDecision.approved, op.username, note, commit=False, final_confirmation=True)
        task = service.create_task(db, d.lead_id, d.eligibility_id, piece.id, op.username, commit=False)
        task.assigned_to, task.execution_mode, task.source_batch_id, task.follow_up_at = (
            d.assigned_to,
            d.execution_mode,
            d.source_batch_id,
            d.follow_up_at,
        )
        d.task_id, d.status = task.id, "converted"
        audit.record(
            db,
            op,
            "confirm_message",
            "communication_draft",
            d.id,
            after={"preview_hash": body.preview_hash, "task_id": str(task.id)},
        )
        if d.execution_mode == "gmail":
            delivery = gmail.preview(db, task.id, check["payload"]["subject"], op)
            gmail.approve(db, [delivery.id], op, False, {str(delivery.id): delivery.request_key})
            return {"task_id": str(task.id), "status": "ready", "message": "已提交发送，请在沟通记录查看结果"}
        if d.execution_mode == "mobile" and body.device_id:
            device = mobile.operator_device(db, body.device_id, op)
            actual = mobile.checked(db, task, device, op.username, body.action)
            if actual != check["payload"]["mobile_context"]["payload"]:
                raise HTTPException(409, "手机或内容已变化，请重新预览")
            job = Execution(
                task_id=task.id,
                lead_id=task.lead_id,
                device_id=device.id,
                confirmed_by=op.username,
                snapshot=actual,
                status="queued",
            )
            db.add(job)
            message = "已交给手机。开启自动执行后，手机会领取并执行；结果将回到本门店，当前尚未确认发送"
            if app := mail.BY_ENGINE.get(actual.get("engine", "")):
                message = f"已加入手机队列，等待 {app.label} 自动发送。请在本门店查看执行结果。"
            elif actual.get("engine") == mail.COMPOSE_ENGINE:
                message = "已加入手机队列。"
                if mail.awaiting_review(db, device):
                    message += mail.DRAFT_WAITING + "。"
                message += mail.DRAFT_INSTRUCTIONS
            db.commit()
            return {
                "task_id": str(task.id),
                "job_id": str(job.id),
                "status": "mobile_queued",
                "message": message,
            }
        db.commit()
        if d.execution_mode == "mobile":
            return {
                "task_id": str(task.id),
                "status": "mobile",
                "message": "消息已准备，请选择手机并确认执行；尚未发送",
            }
        return {"task_id": str(task.id), "status": "manual", "message": "已准备好，请打开联系入口并在完成后记录结果"}
    except (content.ContentError, service.SalesError, gmail_client.GmailServiceError) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
