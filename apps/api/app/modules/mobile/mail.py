"""Personal Gmail on a paired phone. No Gmail OAuth, shared sender or implicit fallback."""

import re
import uuid

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core import audit
from app.core.models import Operator
from app.modules.gmail.models import EmailDelivery
from app.modules.leads.models import Lead
from app.modules.mobile.models import Device, Execution, GmailBinding
from app.modules.sales.models import Channel, ChannelEligibility, ManualTask

MAIL_ACTION = "send_email"
ENGINE = "gmail-compose-v1"
# Single, plain address only. No mailto parameters, display names or recipient lists.
ADDR = re.compile(
    r"[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+"
)
ACTIVE_MAIL = ("ready", "queued", "queued_paused", "sending", "unknown")


def address(value: str | None) -> str:
    if (
        not value
        or len(value) > 254
        or not ADDR.fullmatch(value)
        or ".." in value
        or value.startswith(".")
        or ".@" in value
    ):
        raise HTTPException(422, "请填写一个完整的邮箱地址，不支持多人、抄送或附加参数")
    return value.lower()


def binding(db: Session, owner: str | None) -> GmailBinding | None:
    return db.get(GmailBinding, owner) if owner else None


def public_binding(b: GmailBinding | None, d: Device) -> dict | None:
    if not b or b.device_id != d.id or d.status == "revoked":
        return None
    return {"address": b.address, "revision": str(b.revision)}


def bind(db: Session, d: Device, sender: str | None) -> dict:
    # Called under the mobile advisory lock. Serialize with API confirmations as well.
    from app.modules.gmail.service import LOCK_KEY

    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})
    previous = binding(db, d.owner)
    if sender is None and (not previous or previous.device_id != d.id):
        raise HTTPException(409, "请在原绑定手机解除邮箱")
    if sender is not None:
        sender = address(sender)
        if (
            d.capabilities.get("protocol", 1) < 4
            or "gmail" not in d.capabilities.get("installed", [])
            or not d.capabilities.get("accessibility")
        ):
            raise HTTPException(409, "请升级手机助手，确认已安装 Gmail 并开启无障碍服务")
        if db.scalar(select(GmailBinding.owner).where(GmailBinding.address == sender, GmailBinding.owner != d.owner)):
            raise HTTPException(409, "此发件邮箱已有绑定，请先核对归属")
        if db.scalar(
            select(EmailDelivery.id)
            .join(ManualTask, ManualTask.id == EmailDelivery.task_id)
            .where(
                (ManualTask.assigned_to == d.owner) | (EmailDelivery.approved_by == d.owner),
                EmailDelivery.status.in_(ACTIVE_MAIL),
            )
            .limit(1)
        ):
            raise HTTPException(409, "请先处理公共邮箱待发或待核对的邮件，再启用个人邮箱")
    if previous:
        if sender == previous.address and previous.device_id == d.id:
            return {"gmail": public_binding(previous, d)}
        jobs = list(
            db.scalars(
                select(Execution).where(
                    Execution.device_id == previous.device_id,
                    Execution.snapshot["channel"].astext == "gmail",
                    Execution.status.in_(("queued", "claimed", "sending", "unknown")),
                )
            )
        )
        if any(j.status in ("sending", "unknown") for j in jobs):
            raise HTTPException(409, "请先核对上一封手机邮件的发送结果")
        for j in jobs:
            j.status, j.error = "cancelled", "个人发件邮箱已变更，请重新确认"
    op = db.scalar(select(Operator).where(Operator.username == d.owner))
    old = {"revision": str(previous.revision), "device_id": str(previous.device_id)} if previous else None
    if sender is None:
        assert previous
        db.delete(previous)
        updated = None
    else:
        updated = previous or GmailBinding(owner=d.owner)
        updated.device_id, updated.address, updated.revision = d.id, sender, uuid.uuid4()
        db.add(updated)
    audit.record(
        db,
        op,
        "bind_mobile_gmail" if updated else "unbind_mobile_gmail",
        "mobile_device",
        d.id,
        before=old,
        after={"revision": str(updated.revision)} if updated else None,
    )
    response = {"gmail": public_binding(updated, d)}
    db.commit()
    return response


def duplicate(db: Session, target: str, body: str, task_id: uuid.UUID | None = None) -> bool:
    # Return only existence, even when an assignment changed while delivery was pending.
    jobs = Execution.__table__.c
    api = EmailDelivery.__table__.c
    phone = select(jobs.id).where(
        jobs.status.in_(("queued", "claimed", "sending", "unknown")),
        jobs.snapshot["channel"].astext == "gmail",
        func.lower(jobs.snapshot["target"].astext) == target.lower(),
        func.btrim(jobs.snapshot["body"].astext) == body.strip(" "),
    )
    other = select(api.id).where(
        api.status.in_(ACTIVE_MAIL),
        func.lower(api.payload["to"][0].astext) == target.lower(),
        func.btrim(api.payload["body"].astext) == body.strip(" "),
    )
    if task_id:
        phone = phone.where(jobs.task_id != task_id)
        other = other.where(api.task_id != task_id)
    return bool(db.scalar(select(phone.exists() | other.exists())))


def payload(
    db: Session,
    lead: Lead,
    device: Device,
    actor: str,
    assigned_to: str | None,
    recipient: str | None,
    subject: str,
    body: str,
    action: str,
    task_id: uuid.UUID | None,
) -> dict:
    if not (lead.assigned_to == actor == device.owner == assigned_to):
        raise HTTPException(409, "仅门店负责人可用本人绑定的手机 Gmail 发信，请先核对分配")
    b = binding(db, actor)
    if not b or b.device_id != device.id or device.capabilities.get("protocol", 1) < 4 or action != MAIL_ACTION:
        raise HTTPException(409, "请在本人手机助手「设备 → Gmail 发件邮箱」核对并绑定邮箱")
    if (
        not subject.strip()
        or len(subject) > 200
        or any(c in subject for c in "\r\n\x00")
        or not body.strip()
        or "\x00" in body
    ):
        raise HTTPException(409, "请核对邮件主题和纯文本正文")
    target = address(recipient)
    # Deliberately use table columns: a scoped ORM query would hide conflicts assigned to another rep.
    e, leads = ChannelEligibility.__table__.c, Lead.__table__.c
    conflict = select(e.id).where(
        e.lead_id == leads.id,
        e.channel == Channel.email,
        func.lower(func.btrim(e.contact_ref)) == target,
        leads.assigned_to != actor,
    )
    if db.scalar(select(conflict.exists())):
        raise HTTPException(409, "联系方式归属需核对，请联系销售总监")
    if duplicate(db, target, body, task_id):
        raise HTTPException(409, "该邮箱有相同的在途或待核对邮件，请先核实原邮件")
    return {
        "channel": "gmail",
        "action": MAIL_ACTION,
        "engine": ENGINE,
        "protocol": 4,
        "sender": b.address,
        "binding_revision": str(b.revision),
        "target": recipient,
        "subject": subject,
        "body": body,
        "lead_id": str(lead.id),
    }
