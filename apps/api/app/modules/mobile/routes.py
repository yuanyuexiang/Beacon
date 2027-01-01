"""Authenticated operators confirm jobs; paired devices can only execute their own frozen jobs."""

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import uuid
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session, load_only

from app.core import throttle
from app.core.auth import current_operator, may_send, route_path
from app.core.config import get_settings
from app.core.db import get_db
from app.core.models import Operator
from app.modules.content.models import ContentPiece
from app.modules.leads.models import Lead
from app.modules.mobile import mail
from app.modules.mobile.assistance import PageIn
from app.modules.mobile.assistance import assist as assist_page
from app.modules.mobile.channels import PLATFORMS, destination
from app.modules.mobile.models import Device, Execution, Pairing
from app.modules.mobile.navigation import Screen, advise
from app.modules.sales import service
from app.modules.sales.models import ChannelEligibility, ManualTask, TaskStatus

router = APIRouter(prefix="/mobile", tags=["mobile"])
worker_router = APIRouter(prefix="/api/mobile/device", tags=["mobile-device"])


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(1801105)"))


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PairIn(Input):
    code: str = Field(min_length=6, max_length=128, repr=False)
    label: str = Field(min_length=1, max_length=128)


class Heartbeat(Input):
    label: str | None = Field(default=None, min_length=1, max_length=128)
    account: str = Field(default="", max_length=64)
    accounts: dict[str, str] = Field(default_factory=dict)
    installed: list[str] = Field(default_factory=list, max_length=10)
    ready: bool = False
    accessibility: bool = False
    unlocked: bool | None = None
    app_version: str = Field(max_length=64)
    protocol: Literal[1, 2, 3, 4, 5, 6, 7, 8] = 1


class QueueIn(Input):
    device_id: uuid.UUID
    preview_hash: str = Field(min_length=64, max_length=64)
    action: Literal[
        "direct_message", "message_request", "connection_request", "inmail", "contact_discovery", "public_comment"
    ] = "direct_message"


class AttemptIn(Input):
    lease: str = Field(min_length=16, max_length=128, repr=False)
    attempt: int = Field(ge=1)


class ResultIn(AttemptIn):
    status: Literal["sent", "submitted", "failed", "unknown", "needs_action", "request_submitted", "unavailable"]
    detail: str = Field(default="", max_length=1000)
    reason_code: (
        Literal[
            "not_registered",
            "messaging_unavailable",
            "connection_required",
            "network_error",
            "account_action_required",
            "target_unverified",
            "entry_not_found",
            "send_unconfirmed",
            "gmail_draft_opened",
            "gmail_sent_confirmed",
            "gmail_not_clicked",
            "thunderbird_sent_confirmed",
            "thunderbird_sent_folder_confirmed",
            "thunderbird_not_clicked",
            "thunderbird_submitted",
            "thunderbird_send_failed",
            "thunderbird_compose_open",
            "thunderbird_interrupted",
            "execution_error",
            "sent",
            "request_submitted",
        ]
        | None
    ) = None
    screenshot: str | None = Field(default=None, max_length=900_000, repr=False)


def operator_device(db: Session, identity: uuid.UUID, op: Operator) -> Device:
    row = db.get(Device, identity)
    if not row or row.owner != op.username:
        raise HTTPException(404, "手机不存在或未绑定当前用户")
    return row


def device_auth(request: Request, db: Session = Depends(get_db)) -> Device:
    lock(db)
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
    row = db.scalar(select(Device).where(Device.token_hash == digest(token))) if token else None
    if not row:
        raise HTTPException(401, "设备凭据无效，请重新配对")
    # Revoked devices may only settle an existing attempt, never get a new payload.
    settling = route_path(request).endswith("/result")
    if row.status == "revoked" and not settling:
        raise HTTPException(401, "设备已解除绑定")
    if not settling and not may_send(db, row.owner):
        raise HTTPException(403, "绑定用户已停用或无执行权限")
    return row


def public_device(d: Device) -> dict:
    return {
        "id": str(d.id),
        "label": d.label,
        "owner": d.owner,
        "status": d.status,
        "account": d.account,
        "last_seen_at": d.last_seen_at,
        "online": bool(
            d.status != "revoked"
            and not (d.capabilities or {}).get("connection_paused")
            and d.last_seen_at
            and d.last_seen_at > service.now() - timedelta(seconds=90)
        ),
        "capabilities": d.capabilities,
    }


IN_PROGRESS = ("claimed", "sending")
UNSETTLED = (*IN_PROGRESS, "unknown")


def execution_hold(j: Execution, *, web_db: Session | None = None) -> dict | None:
    """Project the same recovery state for a phone and its owner, even when the phone is offline."""
    if j.status not in UNSETTLED:
        return None
    remaining = max(0, math.ceil((j.lease_until - service.now()).total_seconds())) if j.lease_until else 0
    status = j.status if remaining else "unknown"
    # A cancellation requested during a send isn't an acknowledgement that the phone stopped.
    if remaining and j.status == "unknown" and j.started_at and not j.finished_at:
        status = "sending"
    item = {
        "id": str(j.id),
        "task_id": str(j.task_id),
        "status": status,
        "wait_seconds": remaining,
    }
    if (
        web_db is not None
        and status == "unknown"
        and j.started_at
        and j.snapshot.get("engine") == mail.COMPOSE_ENGINE
        and mail.pauses_for_review(web_db.get(Device, j.device_id))
    ):
        item["gmail_review_required"] = True
    return item


def device_activity(
    db: Session, ids: list[uuid.UUID], *, web: bool = False, protocol: int = 1
) -> dict[uuid.UUID, dict]:
    """Only a live execution occupies the phone. Review items may coexist with it."""
    result: dict[uuid.UUID, dict] = {identity: {"hold": None, "reviews": []} for identity in ids}
    columns = [
        Execution.device_id,
        Execution.task_id,
        Execution.status,
        Execution.lease_until,
        Execution.started_at,
        Execution.finished_at,
    ]
    if web:
        columns.append(Execution.snapshot)
    for j, channel, engine, reason in db.execute(
        select(
            Execution,
            Execution.snapshot["channel"].astext,
            Execution.snapshot["engine"].astext,
            Execution.result["reason_code"].astext,
        )
        .options(load_only(*columns))
        .where(Execution.device_id.in_(ids), Execution.status.in_(UNSETTLED))
        .order_by(Execution.created_at, Execution.id)
    ):
        item = execution_hold(j, web_db=db if web else None)
        if not item:
            continue
        if web:
            item["channel"] = channel or "whatsapp"
            item["lead_name"] = j.snapshot.get("lead_name", "")
            if mail.is_mail(j.snapshot):
                item.update(engine=engine, reason_code=reason)
        elif channel in mail.MAIL_CHANNELS and (
            protocol >= mail.THUNDERBIRD.protocol
            or j.started_at
            and (engine == mail.COMPOSE_ENGINE or protocol == mail.GMAIL.protocol and engine == mail.GMAIL.engine)
        ):
            # 8 能展示所有历史邮件，包括开始前中断的执行。旧助手只标识其能处理的待核对邮件。
            item["channel"] = channel
            if protocol >= mail.GMAIL.protocol:
                item["engine"] = engine
            if reason:
                item["reason_code"] = reason
        activity = result[j.device_id]
        if item["status"] == "unknown":
            activity["reviews"].append(item)
        else:
            activity["hold"] = item
    return result


class PendingDuplicate(HTTPException):
    """An identical message is awaiting review. Other queued work can proceed."""


def check_pending_duplicate(db: Session, platform: str, target: str, body: str) -> None:
    # A second draft can have a different task/content ID and still repeat the same message.
    unresolved = or_(
        Execution.status == "unknown",
        and_(
            Execution.status.in_(IN_PROGRESS),
            or_(Execution.lease_until.is_(None), Execution.lease_until <= service.now()),
        ),
    )
    duplicate = db.scalar(
        select(Execution.id)
        .where(
            unresolved,
            Execution.snapshot["channel"].astext == platform,
            Execution.snapshot["target"].astext == target,
            func.btrim(Execution.snapshot["body"].astext) == body.strip(" "),
        )
        .limit(1)
    )
    if duplicate:
        raise PendingDuplicate(409, "同一渠道、收件人和内容已有待核对记录，请核实原消息，避免重复发送")


def public_job(db: Session, j: Execution) -> dict:
    return {
        "id": str(j.id),
        "task_id": str(j.task_id),
        "device_id": str(j.device_id),
        "status": j.status,
        "hold": execution_hold(j, web_db=db),
        "snapshot": j.snapshot,
        **({"verified_sender": (j.result or {}).get("verified_sender")} if mail.is_mail(j.snapshot) else {}),
        "attempt": j.attempt,
        "created_at": j.created_at,
        "finished_at": j.finished_at,
        "error": j.error,
        "navigation_history": (j.result or {}).get("navigation_history", []),
        "agent_history": (j.result or {}).get("agent_history", []),
        "engine": (j.result or {}).get("engine"),
        "alternate_contact": (j.result or {}).get("alternate_contact"),
        "reason_code": (j.result or {}).get("reason_code"),
        "manually_resolved": j.manually_resolved,
        "screenshot_url": f"/api/mobile/tasks/{j.task_id}/screenshot"
        if not mail.is_mail(j.snapshot) and (j.result or {}).get("screenshot")
        else None,
    }


@router.post("/pairing")
def create_pairing(db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    lock(db)
    # Short numeric codes for the current testing phase; device tokens remain high entropy.
    code = f"{secrets.randbelow(1_000_000):06d}"
    while db.scalar(select(Pairing.id).where(Pairing.code_hash == digest(code))):
        code = f"{secrets.randbelow(1_000_000):06d}"
    # Refresh replaces unused codes for this operator only.
    for previous in db.scalars(select(Pairing).where(Pairing.owner == op.username, Pairing.used_at.is_(None))):
        previous.expires_at = service.now()
    expiry = service.now() + timedelta(minutes=5)
    db.add(Pairing(owner=op.username, code_hash=digest(code), expires_at=expiry))
    db.commit()
    return {"code": code, "expires_at": expiry, "owner": op.username, "server": get_settings().mobile_public_url}


@worker_router.post("/pair")
def pair(body: PairIn, request: Request, db: Session = Depends(get_db)):
    # 6 位配对码只靠失败次数限制防止枚举；先于全局锁检查，避免占用执行队列。
    ip_key = "pair:" + throttle.client_ip(request)
    throttle.check((throttle.PAIR_IP, ip_key), (throttle.PAIR_GLOBAL, "pair"))
    lock(db)
    row = db.scalar(select(Pairing).where(Pairing.code_hash == digest(body.code)).with_for_update())
    if not row or row.used_at or row.expires_at <= service.now() or not may_send(db, row.owner):
        throttle.PAIR_IP.fail(ip_key)
        throttle.PAIR_GLOBAL.fail("pair")
        raise HTTPException(409, "配对码已失效，请在网页重新生成")
    token = secrets.token_urlsafe(48)
    d = Device(owner=row.owner, label=body.label, token_hash=digest(token), status="paired")
    db.add(d)
    row.used_at = service.now()
    db.commit()
    return {"device_id": str(d.id), "token": token, "protocol": 1, "owner": row.owner}


@router.get("/channels")
def channel_catalog(op: Operator = Depends(current_operator)):
    return PLATFORMS


@router.get("/devices")
def devices(db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    rows = [
        d
        for d in db.scalars(select(Device).where(Device.owner == op.username).order_by(Device.created_at.desc()))
        if not (d.capabilities or {}).get("list_hidden")
    ]
    if not rows:
        return []
    activity = device_activity(db, [d.id for d in rows], web=True)
    sender = mail.binding(db, op.username)
    return [{**public_device(d), "gmail": mail.public_binding(db, sender, d), **activity[d.id]} for d in rows]


@router.post("/devices/{identity}/revoke")
def revoke(identity: uuid.UUID, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    lock(db)
    d = operator_device(db, identity, op)
    revoke_device(db, d)
    db.commit()
    return public_device(d)


def revoke_device(db: Session, d: Device) -> None:
    d.status = "revoked"
    for j in db.scalars(
        select(Execution).where(Execution.device_id == d.id, Execution.status.in_(["queued", "claimed", "sending"]))
    ):
        j.status = "unknown" if j.started_at else "cancelled"
        j.error = "设备已解除绑定" if not j.started_at else "发送时设备解除绑定，请核对实际结果"


@router.delete("/devices/{identity}")
def remove_device(identity: uuid.UUID, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    lock(db)
    d = operator_device(db, identity, op)
    revoke_device(db, d)
    d.capabilities = {**(d.capabilities or {}), "list_hidden": True}
    db.commit()
    return {"removed": True}


@worker_router.post("/disconnect")
def disconnect_device(d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    d.status = "paired"
    d.capabilities = {**(d.capabilities or {}), "ready": False, "connection_paused": True}
    db.commit()
    return {"disconnected": True}


@worker_router.post("/unbind")
def unbind_device(d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    revoke_device(db, d)
    db.commit()
    return {"unbound": True}


class GmailBindingIn(Input):
    address: str | None
    verified_from: str | None = None
    expected_revision: uuid.UUID | None = None


@worker_router.post("/gmail")
def configure_gmail(body: GmailBindingIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    mail.lock_deliveries(db)
    if mail.current_app(d):
        if body.address is not None:
            raise HTTPException(409, "新版手机助手直接使用 Gmail 当前登录账号")
        previous = mail.binding(db, d.owner)
        if not previous or previous.revision != body.expected_revision:
            raise HTTPException(409, "发件账号记录已变化，请刷新后再操作")
    if body.address is not None and mail.address(body.address) != mail.address(body.verified_from):
        raise HTTPException(409, "实际发件地址不符，请在 Gmail 切换至工作邮箱")
    response = mail.bind(db, d, body.address)
    db.commit()
    return response


@worker_router.post("/heartbeat")
def heartbeat(body: Heartbeat, d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    if body.protocol == 1 and not re.fullmatch(r"\+[1-9][0-9]{6,14}", body.account):
        raise HTTPException(422, "请填写本方 WhatsApp 国际号码")
    accounts = body.accounts if body.protocol >= 2 else {"whatsapp": body.account}
    if any(p not in PLATFORMS or not v.strip() or len(v) > 256 for p, v in accounts.items()):
        raise HTTPException(422, "请填写有效的平台账号")
    if "whatsapp" in accounts:
        try:
            destination("whatsapp", accounts["whatsapp"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    # 仅 4/5 可沿用旧版已确认的地址。变更执行应用或发送方式必须重新预览。
    previous = (d.capabilities or {}).get("protocol", 1)
    mail_changed = previous != body.protocol and max(previous, body.protocol) >= mail.COMPOSE_PROTOCOL
    old_accounts = (d.capabilities or {}).get("accounts", {"whatsapp": d.account})
    accounts_changed = (d.account and d.account != body.account) or (body.protocol >= 2 and old_accounts != accounts)
    if mail_changed or accounts_changed:
        for j in db.scalars(
            select(Execution).where(Execution.device_id == d.id, Execution.status.in_(["queued", "claimed"]))
        ):
            if mail.is_mail(j.snapshot):
                if mail_changed:
                    j.status, j.error = "cancelled", "手机邮件执行方式已变更，请重新预览并确认邮件"
            elif accounts_changed:
                j.status, j.error = "cancelled", "本方账号改变，请重新确认"
    if body.label and body.label.strip():
        d.label = body.label.strip()
    d.account, d.last_seen_at = body.account, service.now()
    # 此项由服务器按真机实测结果维护。心跳不能声明或清除它。
    capabilities = {**body.model_dump(exclude={"account", "label"}), "accounts": accounts}
    if "gmail_auto_send" in (d.capabilities or {}):
        capabilities["gmail_auto_send"] = d.capabilities["gmail_auto_send"]
    d.capabilities = capabilities
    d.status = "ready" if body.ready and body.accessibility else "paired"
    db.commit()
    return device_state(d, db)


@worker_router.post("/state")
def device_state(d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    count = db.scalar(
        select(func.count()).select_from(Execution).where(Execution.device_id == d.id, Execution.status == "queued")
    )
    protocol = d.capabilities.get("protocol", 1)
    return {
        **device_activity(db, [d.id], protocol=protocol)[d.id],
        "status": d.status,
        "account": d.account,
        "accounts": (d.capabilities or {}).get("accounts", {"whatsapp": d.account} if d.account else {}),
        "label": d.label,
        "gmail": None
        if protocol == mail.THUNDERBIRD.protocol
        else mail.public_binding(db, mail.binding(db, d.owner), d),
        **({"gmail_auto_send": False} if mail.auto_send_unsupported(d) else {}),
        "pending_count": count or 0,
    }


def task_for(db: Session, identity: uuid.UUID) -> ManualTask:
    t = db.get(ManualTask, identity)
    if not t:
        raise HTTPException(404, "任务不存在")
    return t


def _check_device_access(
    db: Session, lead_id: uuid.UUID, d: Device, assigned_to: str | None, confirmed_by: str
) -> None:
    if not may_send(db, confirmed_by) or not may_send(db, d.owner):
        raise HTTPException(409, "手机绑定人或确认人的账号已停用或无执行权限")
    owner = db.scalar(select(Operator).where(Operator.username == d.owner))
    if owner and owner.role in {"admin", "director"}:
        service.check_member_owner(db, lead_id, confirmed_by)
        return
    if assigned_to != d.owner:
        raise HTTPException(409, "请选择任务负责人绑定的手机，或由管理员使用自己的手机代办")
    service.check_member_owner(db, lead_id, d.owner)
    service.check_member_owner(db, lead_id, confirmed_by)


def check_device_access(db: Session, lead_id: uuid.UUID, d: Device, assigned_to: str | None, confirmed_by: str) -> None:
    try:
        _check_device_access(db, lead_id, d, assigned_to, confirmed_by)
    except service.SalesError as exc:
        raise HTTPException(409, str(exc)) from None


def checks(db: Session, t: ManualTask, d: Device, confirmed_by: str, action: str = "direct_message") -> dict:
    db.scalar(select(Lead).where(Lead.id == t.lead_id).with_for_update().execution_options(populate_existing=True))
    db.refresh(t)

    if t.status not in {TaskStatus.pending, TaskStatus.opened}:
        raise HTTPException(409, "任务已暂停、结束或发送，请刷新")
    check_device_access(db, t.lead_id, d, t.assigned_to or t.created_by, confirmed_by)
    service.check_task_owner(db, t)
    service.check_other_than_mobile_in_flight(db, t)
    e, p = db.get(ChannelEligibility, t.eligibility_id), db.get(ContentPiece, t.content_id)
    assert e and p
    service.check_can_contact(db, e, p, task=t)
    if t.channel.value == "email" and t.execution_mode != "mobile":
        raise HTTPException(409, "请在邮件编辑区选择手机邮件并重新预览确认")
    return destination_payload(
        db, t.lead_id, t.channel.value, e.contact_ref, p, d, t.assigned_to or t.created_by, confirmed_by, action, t.id
    )


def destination_payload(
    db: Session,
    lead_id: uuid.UUID,
    channel: str,
    contact_ref: str | None,
    p: ContentPiece,
    d: Device,
    assigned_to: str | None,
    confirmed_by: str,
    action: str = "direct_message",
    task_id: uuid.UUID | None = None,
) -> dict:
    check_device_access(db, lead_id, d, assigned_to, confirmed_by)
    if channel == "email":
        if issue := mail.unavailable(d):
            raise HTTPException(409, issue)
        app = mail.AUTO_APPS.get(d.capabilities.get("protocol", 1), mail.GMAIL)
        if (
            d.status != "ready"
            or d.capabilities.get("connection_paused")
            or not d.last_seen_at
            or d.last_seen_at < service.now() - timedelta(seconds=90)
            or not d.capabilities.get("accessibility")
            or app.channel not in d.capabilities.get("installed", [])
        ):
            raise HTTPException(409, f"请在已安装 {app.channel.capitalize()} 的绑定手机开启工作并保持连接")
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404, "门店不存在")
        envelope = mail.payload(
            db,
            lead,
            d,
            confirmed_by,
            contact_ref,
            (p.spec or {}).get("subject", ""),
            p.body_text or "",
            action,
            task_id,
        )
        return {
            **envelope,
            "content_hash": p.content_hash,
            "lead_name": lead.name,
            "owner": d.owner,
            "task_owner": assigned_to,
            # 仅用于识别确认后的交接。旧快照省略此字段时，门店负责人就是设备绑定人。
            **({"lead_owner": lead.assigned_to} if lead.assigned_to != d.owner else {}),
        }
    try:
        platform, target = destination(channel, contact_ref)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if action not in PLATFORMS[platform]["actions"]:
        raise HTTPException(409, "该渠道不支持此联系动作")
    capabilities = d.capabilities or {}
    modern = capabilities.get("protocol", 1) >= 2
    if action == "public_comment" and capabilities.get("protocol", 1) < 3:
        raise HTTPException(409, "公开留言需要更新到 AI 执行版手机助手")
    if platform != "whatsapp" and not modern:
        raise HTTPException(409, "请更新手机助手并配置此平台账号")
    sender = (capabilities.get("accounts") or {}).get(platform) if modern else d.account
    current_app = modern and not sender
    if current_app:
        sender = str(PLATFORMS[platform]["label"]) + " 当前登录账号"
    if modern and platform not in capabilities.get("installed", []):
        raise HTTPException(409, f"手机尚未检测到 {PLATFORMS[platform]['label']}，请安装后返回手机助手刷新运行检查")
    if not sender:
        raise HTTPException(409, "旧版手机助手需要记录本方号码，请更新手机助手或填写本方号码")
    if d.status == "revoked":
        raise HTTPException(409, "手机已解除绑定，请重新配对")
    if (
        capabilities.get("connection_paused")
        or not d.last_seen_at
        or d.last_seen_at < service.now() - timedelta(seconds=90)
    ):
        raise HTTPException(409, "手机未连接平台，请在手机助手点击重新连接")
    if not capabilities.get("accessibility"):
        raise HTTPException(409, "请在手机系统设置开启“Beacon 手机执行”无障碍服务，再返回 App 点击“检查并准备执行”")
    if d.status != "ready":
        raise HTTPException(409, "手机已连接，请在手机助手任务页点击“检查并准备执行”")
    if p.body_text:
        check_pending_duplicate(db, platform, target, p.body_text)
    lead = db.get(Lead, lead_id)
    return {
        "target": target,
        "sender": sender,
        "body": p.body_text,
        "content_hash": p.content_hash,
        "lead_name": lead.name if lead else "",
        "owner": d.owner,
        "task_owner": assigned_to,
        "channel": platform,
        "protocol": 2 if modern else 1,
        **({"engine": "ai-agent-v1"} if capabilities.get("protocol", 1) >= 3 else {}),
        **({"action": action} if modern else {}),
        **({"sender_mode": "current_app"} if current_app else {}),
    }


def checked(db: Session, t: ManualTask, d: Device, by: str, action: str = "direct_message") -> dict:
    try:
        return checks(db, t, d, by, action)
    except service.SalesError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/tasks/{identity}")
def task_state(identity: uuid.UUID, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    task_for(db, identity)
    j = db.scalar(select(Execution).where(Execution.task_id == identity))
    return public_job(db, j) if j else None


@router.get("/tasks/{identity}/screenshot")
def execution_screenshot(identity: uuid.UUID, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    task = task_for(db, identity)
    lead = db.get(Lead, task.lead_id)
    if not lead or op.role == "member" and lead.assigned_to != op.username:
        raise HTTPException(404, "任务不存在")
    j = db.scalar(select(Execution).where(Execution.task_id == identity))
    picture = (j.result or {}).get("screenshot") if j and not mail.is_mail(j.snapshot) else None
    if not picture:
        raise HTTPException(404, "本次执行没有截图，可能是系统未允许截屏或页面已离开")
    return Response(base64.b64decode(picture), media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.post("/tasks/{identity}/preview")
def preview(
    identity: uuid.UUID, body: QueueIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    lock(db)
    t, d = task_for(db, identity), operator_device(db, body.device_id, op)
    payload = checked(db, t, d, op.username, body.action)
    key = digest(json.dumps({"task": str(t.id), "device": str(d.id), **payload}, sort_keys=True))
    return {"payload": payload, "preview_hash": key}


@router.post("/tasks/{identity}/confirm")
def confirm(
    identity: uuid.UUID, body: QueueIn, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    lock(db)
    t, d = task_for(db, identity), operator_device(db, body.device_id, op)
    existing = db.scalar(select(Execution).where(Execution.task_id == identity))
    if existing:
        return public_job(db, existing)
    view = preview(identity, body, db, op)
    if not hmac.compare_digest(view["preview_hash"], body.preview_hash):
        raise HTTPException(409, "预览已变化，请重新预览")
    j = Execution(
        task_id=t.id,
        lead_id=t.lead_id,
        device_id=d.id,
        confirmed_by=op.username,
        snapshot=view["payload"],
        status="queued",
    )
    db.add(j)
    t.execution_mode = "mobile"
    db.commit()
    return public_job(db, j)


@router.post("/tasks/{identity}/cancel")
def cancel(identity: uuid.UUID, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    lock(db)
    task_for(db, identity)
    j = db.scalar(select(Execution).where(Execution.task_id == identity))
    if not j:
        raise HTTPException(404, "手机执行记录不存在")
    if j.status in {"queued", "claimed"}:
        j.status = "cancelled"
    elif j.status == "sending":
        j.status, j.error = "unknown", "已请求停止；发送动作可能已发生，请核对"
    db.commit()
    return public_job(db, j)


@worker_router.post("/claim")
def claim(d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    # The device lock stays held through expiry and claim. Never requeue an interrupted attempt.
    for active in db.scalars(
        select(Execution)
        .options(
            load_only(
                Execution.task_id, Execution.status, Execution.lease_until, Execution.started_at, Execution.finished_at
            )
        )
        .where(
            Execution.device_id == d.id,
            or_(
                Execution.status.in_(IN_PROGRESS),
                and_(
                    Execution.status == "unknown",
                    Execution.started_at.is_not(None),
                    Execution.finished_at.is_(None),
                    Execution.lease_until > service.now(),
                ),
            ),
        )
    ):
        hold = execution_hold(active)
        if hold and hold["status"] != "unknown":
            return {"job": None, "waiting": "手机正在处理其他任务", "hold": hold}
        active.status, active.error = "unknown", "执行中断，请核对原消息，其他任务可继续"
    db.flush()
    if (d.capabilities or {}).get("unlocked") is False:
        db.commit()
        return {"job": None, "waiting": "等待手机解锁"}
    queued = (
        select(Execution)
        .where(Execution.device_id == d.id, Execution.status == "queued")
        .order_by(Execution.created_at)
        .limit(1)
    )
    j = db.scalar(queued)
    # 跳过无法执行或等待本人核对的邮件，避免停掉手机上其他渠道。
    if j and mail.is_mail(j.snapshot):
        issue = mail.unavailable(d)
        if issue or mail.awaiting_review(db, d):
            if issue:
                j.status, j.error = "cancelled", issue
            channel = Execution.snapshot["channel"].astext
            j = db.scalar(queued.where(or_(channel.is_(None), channel.not_in(mail.MAIL_CHANNELS))))
            if not j:
                db.commit()
                return {"job": None, "waiting": issue or mail.DRAFT_WAITING}
    if not j:
        db.commit()
        return {"job": None}
    try:
        payload = checked(db, task_for(db, j.task_id), d, j.confirmed_by, j.snapshot.get("action", "direct_message"))
        db.refresh(j)
        if j.status != "queued":
            raise HTTPException(409, "任务已取消或已交接")
        if not mail.matches(j.snapshot, payload):
            raise HTTPException(409, "任务或本方账号已变化，请重新确认")
    except HTTPException as exc:
        j.status, j.error = "cancelled", str(exc.detail)
        db.commit()
        # Legacy queues can already contain a duplicate. Skip only that entry without stopping the worker.
        if isinstance(exc, PendingDuplicate) or mail.is_mail(j.snapshot):
            return {"job": None, "waiting": j.error}
        return {"job": None, "blocked": j.error}
    token = secrets.token_urlsafe(32)
    j.status, j.attempt, j.lease_hash, j.lease_until = (
        "claimed",
        j.attempt + 1,
        digest(token),
        service.now() + timedelta(minutes=5),
    )
    db.commit()
    return {"job": {**public_job(db, j), "lease": token}}


def attempt(db: Session, identity: uuid.UUID, d: Device, b: AttemptIn) -> Execution:
    j = db.get(Execution, identity)
    if (
        not j
        or j.device_id != d.id
        or j.attempt != b.attempt
        or not hmac.compare_digest(j.lease_hash or "", digest(b.lease))
    ):
        raise HTTPException(409, "执行凭据或尝试版本无效")
    return j


def claimed_payload(db: Session, d: Device, j: Execution) -> dict:
    payload = checked(db, task_for(db, j.task_id), d, j.confirmed_by, j.snapshot.get("action", "direct_message"))
    db.refresh(j)
    if j.status != "claimed" or not j.lease_until or j.lease_until < service.now():
        raise HTTPException(409, "执行已过期或已开始，不能再次发送")
    if j.snapshot.get("channel") == mail.THUNDERBIRD.channel and d.capabilities.get("unlocked") is False:
        raise HTTPException(409, "手机屏幕未解锁，无法核对 Thunderbird 写信页")
    # 上一封的交接回执可能在本次领取后才补传。
    if mail.is_mail(j.snapshot) and mail.awaiting_review(db, d):
        raise HTTPException(409, mail.DRAFT_WAITING)
    if not mail.matches(j.snapshot, payload):
        raise HTTPException(409, "发送快照已变化")
    return payload


class GmailSenderIn(AttemptIn):
    sender: str = Field(min_length=1, max_length=254)


@worker_router.post("/jobs/{identity}/gmail-sender")
def gmail_sender(
    identity: uuid.UUID, body: GmailSenderIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)
):
    j = attempt(db, identity, d, body)
    if d.capabilities.get("protocol") != 5 or j.snapshot.get("engine") != mail.CURRENT_ENGINE:
        raise HTTPException(409, "当前任务不支持 Gmail 发件账号核对")
    mail.lock_deliveries(db)
    claimed_payload(db, d, j)
    sender = mail.verify_sender(db, d, j, body.sender)
    db.commit()
    return {"sender": sender}


@worker_router.post("/jobs/{identity}/start")
def start(identity: uuid.UUID, body: AttemptIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    j = attempt(db, identity, d, body)
    payload = claimed_payload(db, d, j)
    mail.require_verified_sender(j, payload)
    j.status, j.started_at = "sending", service.now()
    db.commit()
    return {"status": "sending"}


@worker_router.post("/jobs/{identity}/result")
def result(identity: uuid.UUID, body: ResultIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    j = attempt(db, identity, d, body)
    from app.modules.mobile.settlement import apply_result, checked_result

    t = task_for(db, j.task_id)
    db.refresh(t, with_for_update=True)
    body = checked_result(j, body)
    if mail.is_mail(j.snapshot) and not j.started_at and j.status == "cancelled":
        # /start 已明确拒绝，允许手机结束本地日志，迟到的回执不能重开已取消的邮件。
        return public_job(db, j)
    apply_result(j, t, body, d.owner)
    db.commit()
    return public_job(db, j)


class Resolution(Input):
    sent: bool
    reason: str = Field(min_length=4, max_length=1000)


@router.post("/tasks/{identity}/resolve")
def resolve(
    identity: uuid.UUID, body: Resolution, db: Session = Depends(get_db), op: Operator = Depends(current_operator)
):
    lock(db)
    t = task_for(db, identity)
    j = db.scalar(select(Execution).where(Execution.task_id == identity))
    # An interrupted phone may never call /claim again. Accept the same expired
    # attempt we show in the review UI, under the same lock as start/result.
    if not j or not (hold := execution_hold(j)) or hold["status"] != "unknown":
        raise HTTPException(409, "仅能核对结果未知的手机执行")
    if len(body.reason.strip()) < 4:
        raise HTTPException(422, "请填写至少四个字的核对说明")
    from app.modules.mobile.settlement import reconcile

    db.refresh(t, with_for_update=True)
    reconcile(j, t, body, op.username)
    db.commit()
    return public_job(db, j)


class InboundIn(Input):
    body: str = Field(min_length=1, max_length=4000)
    confirmed_incoming: Literal[True]


@worker_router.post("/jobs/{identity}/inbound")
def inbound(identity: uuid.UUID, body: InboundIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)):
    j = db.get(Execution, identity)
    if not j or j.device_id != d.id:
        raise HTTPException(404, "执行记录不存在")
    if mail.is_mail(j.snapshot):
        raise HTTPException(409, "请在网页客户沟通中按邮箱记录回复")
    t = task_for(db, j.task_id)
    try:
        check_device_access(db, j.lead_id, d, t.assigned_to or t.created_by, d.owner)
    except (HTTPException, service.SalesError):
        raise HTTPException(403, "门店已交接或账号无权限，不能回填此会话") from None
    if body.body.strip() == j.snapshot.get("body", "").strip():
        raise HTTPException(409, "内容与本方发出的消息一致，请只记录客户真实回复")
    key = "mobile:" + str(j.id) + ":" + digest(body.body.strip())[:32]
    event, created = service.record_event(
        db,
        j.lead_id,
        {
            "event_key": key,
            "kind": "reply",
            "channel": t.channel.value,
            "payload": {
                "summary": body.body.strip(),
                "source": "mobile",
                "task_id": str(t.id),
                "confirmed_incoming": True,
            },
        },
        d.owner,
    )
    return {"id": str(event.id), "created": created}


@worker_router.post("/account-assistance")
def account_assistance(body: "PageIn", db: Session = Depends(get_db), device: Device = Depends(device_auth)):
    # Release the device-auth advisory lock before a potentially slow model call.
    db.commit()
    return assist_page(body)


class NavigationIn(AttemptIn):
    screen: Screen


class ProgressIn(AttemptIn):
    navigation_history: list[Annotated[str, Field(max_length=240)]] = Field(default_factory=list, max_length=12)
    stage: Literal["opening", "finding_entry", "reading_page", "composing", "verifying_send"]
    detail: str = Field(default="", max_length=240)


def navigation_job(db: Session, identity: uuid.UUID, device: Device, body: AttemptIn) -> Execution:
    j = attempt(db, identity, device, body)
    if mail.is_mail(j.snapshot):
        raise HTTPException(409, "手机邮件禁用页面导航和截图")
    if j.status != "claimed" or not j.lease_until or j.lease_until < service.now():
        raise HTTPException(409, "任务已停止或执行租约过期")
    payload = checked(db, task_for(db, j.task_id), device, j.confirmed_by, j.snapshot.get("action", "direct_message"))
    if payload != j.snapshot:
        raise HTTPException(409, "任务已变化，请重新确认")
    return j


@worker_router.post("/jobs/{identity}/navigation")
def navigation(
    identity: uuid.UUID, body: NavigationIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)
):
    j = navigation_job(db, identity, d, body)
    count = (j.result or {}).get("navigation_calls", 0)
    if count >= 4:
        return {
            "action": "needs_action",
            "detail": "多次观察后仍未找到聊天入口，消息已保留",
            "screen_id": body.screen.screen_id,
        }
    j.result = {**(j.result or {}), "navigation_calls": count + 1, "progress": "AI 正在查找联系入口"}
    j.error = "AI 正在查找联系入口"
    snapshot = dict(j.snapshot)
    db.commit()
    try:
        return advise(body.screen, snapshot)
    except ValueError:
        return {
            "action": "needs_action",
            "detail": "页面识别结果无效，请重新观察或接管",
            "screen_id": body.screen.screen_id,
        }


@worker_router.post("/jobs/{identity}/progress")
def execution_progress(
    identity: uuid.UUID, body: ProgressIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)
):
    j = attempt(db, identity, d, body)
    if j.status not in {"claimed", "sending"} or not j.lease_until or j.lease_until < service.now():
        raise HTTPException(409, "任务已停止或执行租约过期")
    if mail.is_mail(j.snapshot) and (body.navigation_history or body.detail):
        raise HTTPException(422, "手机邮件只上报执行阶段")
    stages = {
        "opening": "正在打开目标主页",
        "finding_entry": "正在查找联系入口",
        "reading_page": "正在识别当前页面",
        "composing": "正在填写消息",
        "verifying_send": "正在核对发送结果",
    }
    if app := mail.BY_ENGINE.get(j.snapshot.get("engine", "")):
        stages.update(
            opening=f"正在打开 {app.label} 写信页",
            composing="正在核对收件人和邮件内容",
            verifying_send=f"正在核对 {app.label} 发送结果",
        )
    elif j.snapshot.get("engine") == mail.COMPOSE_ENGINE:
        stages.update(opening="正在打开手机 Gmail，请本人核对后发送", composing="正在准备 Gmail 写信内容")
    elif j.snapshot.get("channel") == "gmail":
        stages.update(opening="正在打开 Gmail 写信页", composing="正在核对发件地址和邮件内容")
    j.error = stages[body.stage] + (f"：{body.detail}" if body.detail else "")
    j.result = {**(j.result or {}), "progress": j.error, "stage": body.stage}
    if body.navigation_history:
        j.result = {**j.result, "navigation_history": body.navigation_history}
    db.commit()
    return {"status": j.status, "progress": j.error}


@worker_router.post("/jobs/{identity}/agent")
def agent_step(
    identity: uuid.UUID, body: NavigationIn, d: Device = Depends(device_auth), db: Session = Depends(get_db)
):
    from app.modules.mobile.agent import decide

    j = attempt(db, identity, d, body)
    if mail.is_mail(j.snapshot):
        raise HTTPException(409, "手机邮件禁用 AI 导航")
    if j.status not in {"claimed", "sending"} or not j.lease_until or j.lease_until < service.now():
        raise HTTPException(409, "任务已停止或执行租约过期")
    payload = checked(db, task_for(db, j.task_id), d, j.confirmed_by, j.snapshot.get("action", "direct_message"))
    if payload != j.snapshot:
        raise HTTPException(409, "任务内容已变化，请重新确认")
    calls = (j.result or {}).get("agent_calls", 0)
    sending = j.status == "sending"
    if calls >= 24:
        return {
            "action": "finish",
            "outcome": "unknown" if sending else "needs_action",
            "detail": "本轮执行未取得进展，已保留步骤，可人工接管",
            "screen_id": body.screen.screen_id,
        }
    j.result = {**(j.result or {}), "agent_calls": calls + 1, "engine": "ai-agent-v1"}
    snapshot = dict(j.snapshot)
    invalid_steps = (j.result or {}).get("agent_invalid_steps", 0)
    db.commit()
    invalid_reason = None
    try:
        advice = decide(body.screen, snapshot, sending=sending)
    except ValueError as exc:
        invalid_steps += 1
        invalid_reason = "AI 返回的动作格式不正确" if isinstance(exc, ValidationError) else str(exc)[:160]
        advice = {
            "action": "wait" if invalid_steps < 3 else "finish",
            "outcome": None if invalid_steps < 3 else "unknown" if sending else "needs_action",
            "detail": f"上一步 AI 动作未执行：{invalid_reason}；"
            + (
                "请根据当前页面纠正控件和收件人，重新选择动作"
                if invalid_steps < 3
                else "连续识别失败，已保留消息和现场"
            ),
            "screen_id": body.screen.screen_id,
        }
    # Model calls release locks; a stop or content change during inference must win.
    db.expire_all()
    j = attempt(db, identity, d, body)
    if j.status not in {"claimed", "sending"} or not j.lease_until or j.lease_until < service.now():
        raise HTTPException(409, "任务已停止")
    fresh = checked(db, task_for(db, j.task_id), d, j.confirmed_by, j.snapshot.get("action", "direct_message"))
    if fresh != snapshot or (j.status == "sending") != sending or (j.result or {}).get("agent_calls") != calls + 1:
        raise HTTPException(409, "任务或执行阶段已改变")
    history = list((j.result or {}).get("agent_history", []))
    history.append(
        {
            "step": calls + 1,
            "action": advice["action"],
            "detail": advice["detail"],
            "model": advice.get("model"),
            "screen_id": body.screen.screen_id,
        }
    )
    extra = {}
    if advice["action"] == "alternate":
        node = next((n for n in body.screen.nodes if n.id == advice.get("node_id")), None)
        extra["alternate_contact"] = {
            "channel": advice.get("alternate_channel"),
            "label": node.text if node else "",
            "source": snapshot["target"],
            "target": advice.get("alternate_target"),
        }
    j.result = {
        **(j.result or {}),
        "agent_history": history[-24:],
        "agent_invalid_steps": invalid_steps if invalid_reason else 0,
        "progress": advice["detail"],
        **extra,
    }
    j.error = advice["detail"]
    j.lease_until = service.now() + timedelta(minutes=5)
    db.commit()
    return advice


class TransferIn(Input):
    contact_ref: str = Field(min_length=1, max_length=256)


@router.post("/tasks/{identity}/alternate")
def adopt_alternate(
    identity: uuid.UUID,
    body: TransferIn,
    db: Session = Depends(get_db),
    op: Operator = Depends(current_operator),
):
    """Explicitly adopt a discovered contact; preparing another channel never sends it."""
    from app.core import audit
    from app.modules.sales import contacts
    from app.modules.sales.contact_visibility import existing_contact
    from app.modules.sales.models import Channel

    task = task_for(db, identity)
    service.check_member_owner(db, task.lead_id, op.username)
    if not may_send(db, op.username):
        raise HTTPException(403, "当前账号不能准备联系")
    job = db.scalar(select(Execution).where(Execution.task_id == identity).with_for_update())
    suggestion = (job.result or {}).get("alternate_contact") if job else None
    if not suggestion:
        raise HTTPException(409, "本次任务没有其他渠道入口")
    platform = suggestion.get("channel")
    ref = body.contact_ref.strip()
    try:
        if platform == "email":
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", ref):
                raise ValueError("请填写有效邮箱")
            ref = ref.lower()
        else:
            _, ref = destination(platform, ref)
        channel = Channel.other_social if platform in {"x", "youtube"} else Channel(platform)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    contacts.record_contacts(
        db,
        task.lead_id,
        [
            {
                "channel": channel,
                "contact_ref": ref,
                "contact_source": suggestion["source"],
            }
        ],
    )
    contact = existing_contact(db, task.lead_id, channel, ref)
    if not contact:
        raise HTTPException(409, "该联系方式已被抑制或不可用")
    audit.record(
        db,
        op,
        "adopt_mobile_contact",
        "lead",
        task.lead_id,
        after={"task_id": str(identity), "contact_id": str(contact.id), "channel": channel},
    )
    db.commit()
    return {"lead_id": str(task.lead_id), "contact_id": str(contact.id), "channel": channel}
