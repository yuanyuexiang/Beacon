"""Meta API 已停用（2026-12-02）：只保留历史社媒发送记录的人工结案入口，不再连接平台或发送。"""

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core import audit
from app.core.auth import current_operator
from app.core.db import get_db
from app.core.models import Operator
from app.modules.outreach.models import OutreachDelivery
from app.modules.sales import service, workbench
from app.modules.sales.models import ManualTask, TaskStatus

# 沿用原社媒发送锁，避免与历史流程的残留请求交错。
LOCK_KEY = 480012

router = APIRouter(prefix="/outreach/legacy", tags=["outreach-legacy"])


def public(d: OutreachDelivery) -> dict:
    return {
        "id": str(d.id),
        "task_id": str(d.task_id),
        "status": d.status,
        "sent_at": d.sent_at,
        "platform_message_id": d.platform_message_id,
        "last_error": d.last_error,
        "created_at": d.created_at,
    }


def require_admin(op: Operator) -> None:
    if op.role != "admin":
        raise HTTPException(403, "此操作需要管理员权限")


@router.get("/deliveries")
def unresolved(db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    require_admin(op)
    rows = db.scalars(
        select(OutreachDelivery)
        .where(OutreachDelivery.status.in_(["sending", "unknown"]))
        .order_by(OutreachDelivery.created_at)
    )
    return [public(d) for d in rows]


class Resolve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["sent", "not_sent"]
    sent_at: AwareDatetime | None = None
    message_id: str | None = Field(default=None, max_length=256)
    reason: str = Field(min_length=10, max_length=1000)
    confirmed: Literal[True]
    next_mode: Literal["manual", "mobile"] | None = None

    @model_validator(mode="after")
    def evidence(self):
        if self.status == "sent" and self.next_mode is not None:
            raise ValueError("只有确认未发出的任务可以切换执行方式")
        if self.status == "sent" and not self.sent_at:
            raise ValueError("确认已发送时须提供平台上的实际发送时间")
        if self.sent_at and self.sent_at > datetime.now(UTC):
            raise ValueError("实际发送时间不能晚于现在")
        return self


@router.post("/deliveries/{did}/resolve")
def resolve(did: uuid.UUID, body: Resolve, db: Session = Depends(get_db), op: Operator = Depends(current_operator)):
    """管理员在平台上人工核对后结案；未知结果不会被自动当作未发送。"""
    require_admin(op)
    db.execute(text(f"select pg_advisory_xact_lock({LOCK_KEY})"))
    d = db.scalar(select(OutreachDelivery).where(OutreachDelivery.id == did).with_for_update())
    if not d or d.status not in {"sending", "unknown"}:
        raise HTTPException(409, "只能处理结果未知的历史社媒记录")
    task = db.get(ManualTask, d.task_id)
    if task is None:
        raise HTTPException(404, "对应任务不存在")
    workbench.lead_or_404(db, task.lead_id, lock=True)
    db.refresh(task, with_for_update=True)
    if body.status == "sent":
        d.status, d.sent_at, d.platform_message_id = "sent", body.sent_at, body.message_id
        d.last_error, d.approval_token = None, None
        task.status, task.sent_at, task.sent_recorded_at = TaskStatus.sent_social, body.sent_at, datetime.now(UTC)
        task.sent_by = d.approved_by or op.username
    else:
        if task.execution_mode == "social" and task.status in service.OPEN_STATUSES:
            mode = body.next_mode or "manual"
            workbench.check_mode(task.channel.value, mode)
            task.execution_mode = mode
        d.status, d.last_error, d.approval_token = "failed", "管理员核对确认未发出（Meta API 已停用）", None
    audit.record(
        db,
        op,
        "resolve_legacy_social",
        "outreach_delivery",
        d.id,
        after={
            "status": body.status,
            "message_id": body.message_id,
            "evidence": body.reason,
            "execution_mode": task.execution_mode,
        },
    )
    db.commit()
    return public(d)
