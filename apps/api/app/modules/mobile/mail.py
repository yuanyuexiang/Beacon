"""Mail on a paired phone. Each confirmation and receipt belongs to one app and protocol."""

import re
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core import audit
from app.core.models import Operator
from app.modules.gmail.models import EmailDelivery
from app.modules.leads.models import Lead
from app.modules.mobile.models import Device, Execution, GmailBinding
from app.modules.sales.models import ManualTask

MAIL_ACTION = "send_email"
ENGINE = "gmail-compose-v1"
CURRENT_ENGINE = "gmail-compose-v2"
COMPOSE_ENGINE = "gmail-compose-v3"
COMPOSE_PROTOCOL = 6
APP_UNSUPPORTED = "这台手机不支持 Gmail 自动发送。系统保护了 Gmail 写信页，助手无法核对收件人和内容。"
THUNDERBIRD_UNAVAILABLE = "请在绑定手机安装或启用 Thunderbird 正式版，确认可以打开写信页。"
DRAFT_OPENED = "gmail_draft_opened"
DRAFT_INSTRUCTIONS = (
    "请在手机 Gmail 核对发件账号、收件人、主题和正文，需要发送时手动点击发送，再回网页核对结果。已发出请勿重发。"
)
DRAFT_WAITING = "请先在网页核对上一封 Gmail 邮件，再处理下一封"
CURRENT_SENDER = "Gmail 当前登录账号"
OWN_DEVICE_REQUIRED = "请为手机邮件选择本人绑定的设备"
# Single, plain address only. No mailto parameters, display names or recipient lists.
ADDR = re.compile(
    r"[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+"
)
ACTIVE_MAIL = ("ready", "queued", "queued_paused", "sending", "unknown")


@dataclass(frozen=True)
class MailApp:
    protocol: int
    channel: str
    engine: str
    label: str
    sender: str
    sent: str
    not_clicked: str
    folder_sent: str | None = None


GMAIL = MailApp(7, "gmail", "gmail-app-v4", "手机 Gmail", CURRENT_SENDER, "gmail_sent_confirmed", "gmail_not_clicked")
THUNDERBIRD = MailApp(
    8,
    "thunderbird",
    "thunderbird-app-v1",
    "Thunderbird",
    "Thunderbird 当前账号",
    "thunderbird_sent_confirmed",
    "thunderbird_not_clicked",
    folder_sent="thunderbird_sent_folder_confirmed",
)
AUTO_APPS = {app.protocol: app for app in (GMAIL, THUNDERBIRD)}
BY_ENGINE = {app.engine: app for app in AUTO_APPS.values()}
# 1.0.13 沿用协议 8。提交只说明客户端接受了发送操作，旧版的两种已发凭据仍按原义处理。
THUNDERBIRD_RESULTS = {
    "thunderbird_submitted": ("submitted", "已提交发送。Thunderbird 写信页已关闭，未观察到发送错误。"),
    "thunderbird_send_failed": ("failed", "Thunderbird 提示发送失败，未自动重试。"),
    "thunderbird_compose_open": ("unknown", "写信页仍未关闭，请检查 Thunderbird 并核对本次邮件，切勿重发。"),
    "thunderbird_interrupted": ("unknown", "Thunderbird 发送过程被中断，请核对本次邮件，切勿重发。"),
}
BY_RECEIPT = {code: app for app in AUTO_APPS.values() for code in (app.sent, app.not_clicked, app.folder_sent) if code}
BY_RECEIPT.update(dict.fromkeys(THUNDERBIRD_RESULTS, THUNDERBIRD))
MAIL_CHANNELS = (GMAIL.channel, THUNDERBIRD.channel)


def is_mail(snapshot: dict) -> bool:
    return snapshot.get("channel") in MAIL_CHANNELS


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


def current_app(d: Device) -> bool:
    return (d.capabilities or {}).get("protocol", 1) >= 5


def auto_send_unsupported(d: Device) -> bool:
    capabilities = d.capabilities or {}
    return capabilities.get("protocol") == GMAIL.protocol and capabilities.get("gmail_auto_send") is False


def unavailable(d: Device) -> str | None:
    if auto_send_unsupported(d):
        return APP_UNSUPPORTED
    caps = d.capabilities or {}
    if caps.get("protocol") == THUNDERBIRD.protocol and THUNDERBIRD.channel not in caps.get("installed", []):
        return THUNDERBIRD_UNAVAILABLE
    return None


def pauses_for_review(d: Device | None) -> bool:
    # 只有协议 6 要为本人保留写信页。升级后保留历史记录和相同收件人、正文的防重检查。
    return bool(d and d.capabilities.get("protocol") == COMPOSE_PROTOCOL)


def awaiting_review(db: Session, d: Device) -> bool:
    if not pauses_for_review(d):
        return False
    # /start 成功后，即使手机在打开写信页和上传回执之间中断，也不能让下一封覆盖它。
    pending = select(Execution.id).where(
        Execution.device_id == d.id,
        Execution.status == "unknown",
        Execution.snapshot["engine"].astext == COMPOSE_ENGINE,
        Execution.started_at.is_not(None),
    )
    return bool(db.scalar(select(pending.exists())))


def _can_use(db: Session, b: GmailBinding, d: Device) -> bool:
    if b.owner != d.owner or d.status == "revoked":
        return False
    # 换机后仍核对上次的地址。不能从另一台仍在使用的手机接管邮箱。
    if b.device_id == d.id:
        return True
    return current_app(d) and db.scalar(select(Device.status).where(Device.id == b.device_id)) == "revoked"


def public_binding(db: Session, b: GmailBinding | None, d: Device) -> dict | None:
    if not b or not _can_use(db, b, d):
        return None
    return {"address": b.address, "revision": str(b.revision)}


def lock_deliveries(db: Session) -> None:
    # 与确认发送保持相同锁顺序：手机、公共邮箱、门店。
    from app.modules.gmail.service import LOCK_KEY

    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})


def bind(db: Session, d: Device, sender: str | None) -> dict:
    """由调用方持有手机和发件锁，并与本次任务的发件核对记录一起提交。"""
    previous = binding(db, d.owner)
    if sender is None and (not previous or not _can_use(db, previous, d)):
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
            raise HTTPException(409, "此发件邮箱已由其他成员使用，请切换至本人的工作账号")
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
            return {"gmail": public_binding(db, previous, d)}
        jobs = list(
            db.scalars(
                select(Execution).where(
                    Execution.device_id.in_([previous.device_id, d.id] if sender is None else [previous.device_id]),
                    Execution.snapshot["channel"].astext == "gmail",
                    Execution.snapshot["engine"].astext.is_distinct_from(COMPOSE_ENGINE),
                    Execution.snapshot["engine"].astext.is_distinct_from(GMAIL.engine),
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
        # 原手机已解绑，用户在新手机上预览的仍是同一个发件人。只迁移设备归属，
        # 保留本次预览核对过的版本。清除、换号或旧版重新绑定仍生成新版本。
        transfer = previous and current_app(d) and previous.address == sender and _can_use(db, previous, d)
        revision = previous.revision if previous and transfer else uuid.uuid4()
        updated = previous or GmailBinding(owner=d.owner)
        updated.device_id, updated.address, updated.revision = d.id, sender, revision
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
    db.flush()
    return {"gmail": public_binding(db, updated, d)}


def duplicate(db: Session, target: str, body: str, task_id: uuid.UUID | None = None) -> bool:
    # Return only existence, even when an assignment changed while delivery was pending.
    jobs = Execution.__table__.c
    api = EmailDelivery.__table__.c
    phone = select(jobs.id).where(
        jobs.status.in_(("queued", "claimed", "sending", "unknown")),
        jobs.snapshot["channel"].astext.in_(MAIL_CHANNELS),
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
    recipient: str | None,
    subject: str,
    body: str,
    action: str,
    task_id: uuid.UUID | None,
) -> dict:
    if device.owner != actor:
        raise HTTPException(409, OWN_DEVICE_REQUIRED)
    # 仅旧版 4/5 读取 Gmail 绑定，不能把旧发件地址套到其他应用上。
    protocol = device.capabilities.get("protocol", 1)
    app = AUTO_APPS.get(protocol)
    b = binding(db, actor) if protocol in (4, 5) else None
    if action != MAIL_ACTION:
        raise HTTPException(409, "请使用发送邮件动作")
    if protocol < 4 or protocol == 4 and not b:
        raise HTTPException(409, "请更新手机助手，使用 Gmail 当前登录账号")
    if b and not _can_use(db, b, device):
        raise HTTPException(409, "请使用上次发件的手机，或在原手机的 Gmail 渠道清除上次识别")
    if (
        not subject.strip()
        or len(subject) > 200
        or any(c in subject for c in "\r\n\x00")
        or not body.strip()
        or "\x00" in body
    ):
        raise HTTPException(409, "请核对邮件主题和纯文本正文")
    target = address(recipient)
    if duplicate(db, target, body, task_id):
        raise HTTPException(409, "该邮箱有相同的在途或待核对邮件，请先核实原邮件")
    mode: dict = {"protocol": 4, "engine": ENGINE}
    sender = b.address if b else CURRENT_SENDER
    if app:
        sender = app.sender
        mode = {"protocol": app.protocol, "engine": app.engine, "sender_mode": "current_app"}
    elif protocol == COMPOSE_PROTOCOL:
        mode = {"protocol": COMPOSE_PROTOCOL, "engine": COMPOSE_ENGINE, "sender_mode": "manual_confirm"}
    elif protocol == 5:
        mode = {"protocol": 5, "engine": CURRENT_ENGINE, "sender_mode": "current_app"}
    elif protocol != 4:
        raise HTTPException(409, "手机邮件协议不受支持，请更新手机助手")
    return {
        "channel": app.channel if app else "gmail",
        "action": MAIL_ACTION,
        **mode,
        "sender": sender,
        **({"binding_revision": str(b.revision)} if b else {}),
        "target": recipient,
        "subject": subject,
        "body": body,
        "lead_id": str(lead.id),
    }


def matches(snapshot: dict, live: dict) -> bool:
    """保持确认时的收件人、内容、归属和已有的发件人约束，兼容升级前队列。"""
    if snapshot == live:
        return True
    if live.get("engine") != CURRENT_ENGINE or live.get("sender_mode") != "current_app":
        return False
    expected = dict(live)
    if snapshot.get("engine") == ENGINE and "binding_revision" in snapshot:
        expected.pop("sender_mode")
        expected.update(engine=ENGINE, protocol=4)
    elif snapshot.get("engine") == CURRENT_ENGINE and "binding_revision" not in snapshot:
        # 多封邮件可能在首次识别账号前就已确认，不能因此丢弃其余队列。
        expected.pop("binding_revision", None)
        expected["sender"] = CURRENT_SENDER
    else:
        return False
    return snapshot == expected


def verify_sender(db: Session, d: Device, j: Execution, sender: str) -> str:
    """仅用于已领取的当前账号任务。先核对空白写信页的 From，再允许填写客户资料。"""
    actual = address(sender)
    previous = binding(db, d.owner)
    if previous and previous.address != actual:
        raise HTTPException(
            409, "Gmail 发件账号已变化，请切回原账号。若要换号，请在 Gmail 渠道清除上次识别并重新确认邮件"
        )
    if not previous or previous.device_id != d.id:
        bind(db, d, actual)
    current = binding(db, d.owner)
    assert current is not None
    j.result = {
        **(j.result or {}),
        "verified_sender": current.address,
        "sender_revision": str(current.revision),
        "sender_attempt": j.attempt,
    }
    return current.address


def require_verified_sender(j: Execution, live: dict) -> None:
    if j.snapshot.get("engine") != CURRENT_ENGINE:
        return
    proof = j.result or {}
    if (
        not live.get("binding_revision")
        or proof.get("sender_revision") != live["binding_revision"]
        or proof.get("verified_sender") != live["sender"]
        or proof.get("sender_attempt") != j.attempt
    ):
        raise HTTPException(409, "请先核对本次 Gmail 写信页的实际发件账号")
