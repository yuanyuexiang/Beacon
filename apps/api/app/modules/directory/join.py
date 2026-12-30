"""门店池原地建单。预览只读，确认时按相同条件核对成员、来源版本与负责人。"""

import hmac
import json
import re
import uuid
from collections import Counter
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer

from app.core import audit
from app.core.auth import lock_current
from app.core.config import get_settings
from app.core.db import get_db
from app.core.models import Operator
from app.modules.directory import service
from app.modules.directory.models import Entry, Region
from app.modules.leads import assignment, workflows
from app.modules.leads.models import Batch, BatchLead, Lead

router = APIRouter()
View = Literal["current", "added", "changed", "missing", "all"]
MAX_ENTRIES = 5000


class Selection(BaseModel):
    model_config = {"extra": "forbid"}
    authority_id: int = Field(gt=0, le=2147483647)
    business_type_id: Literal[1, 7843, 7844] | None = None
    view: View = "current"
    q: str = Field(default="", max_length=256)
    scope: Literal["filtered", "selected"]
    fhrsids: list[Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]] | None = Field(
        default=None, min_length=1, max_length=MAX_ENTRIES
    )
    mode: Literal["create", "append"]
    batch_key: str = Field(min_length=1, max_length=64)
    lookup: bool = Field(strict=True)
    assigned_to: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        if (self.scope == "selected") != bool(self.fhrsids):
            raise ValueError("请选择当前筛选范围或明确勾选门店")
        if self.fhrsids and len(set(self.fhrsids)) != len(self.fhrsids):
            raise ValueError("勾选的门店不能重复")
        key = self.batch_key
        if key.strip() != key or key in {".", ".."} or re.search(r"[\\/?#\x00-\x1f]", key):
            raise ValueError("请使用有效的名单名称")
        if "\x00" in self.q or "\x00" in (self.assigned_to or ""):
            raise ValueError("筛选或接收人无效")
        return self


class Confirmation(Selection):
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


def entry_filters(authority_id: int, business_type_id: int | None, view: View, q: str):
    if "\x00" in q:
        raise HTTPException(422, "无效的搜索条件")
    where = [Entry.authority_id == authority_id]
    if business_type_id is not None:
        where.append(Entry.business_type_id == business_type_id)
    if view != "all":
        where.append(Entry.present.is_(view != "missing"))
    if view == "added":
        where.append(Entry.discovery_kind == "added")
    elif view == "changed":
        where.append(Entry.last_change_kind.in_(["changed", "reappeared"]))
    if q.strip():
        where.append(Entry.name.icontains(q.strip(), autoescape=True))
    return where


def memberships(db: Session, entries: list[Entry]) -> dict[str, dict]:
    """仅批量关联当前页，避免逐行加载主档和联系方式。"""
    rows = db.execute(
        select(Lead.source_key, Lead.id, Lead.assigned_to, Batch.batch_key)
        .outerjoin(BatchLead, BatchLead.lead_id == Lead.id)
        .outerjoin(Batch, Batch.id == BatchLead.batch_id)
        .where(Lead.source_key.in_([e.data["source_key"] for e in entries]))
        .order_by(Batch.created_at.desc(), Batch.batch_key)
    )
    result: dict[str, dict] = {}
    for key, identity, owner, name in rows:
        info = result.setdefault(key, {"lead_id": identity, "assigned_to": owner, "batch_keys": []})
        if name:
            info["batch_keys"].append(name)
    return result


def get_region(db: Session, authority_id: int, *, lock: bool = False) -> Region:
    region = db.get(Region, authority_id, with_for_update={"read": True} if lock else None)
    if not region:
        raise HTTPException(404, "地区不存在")
    return region


def same_region(region: Region):
    # 同名不同地区的旧名单还要校验已保存的地区 ID。
    other = select(workflows.Workflow.id).where(
        workflows.Workflow.batch_id == Batch.id,
        workflows.Workflow.kind.in_(["create", "append"]),
        workflows.Workflow.params["authority_id"].as_integer() != region.authority_id,
    )
    return select(Batch).where(Batch.region == region.name, Batch.country == "GB", ~other.exists())


def authority_matches(batch: Batch, region: Region) -> bool:
    match = re.search(r"localAuthorityId=(\d+)", batch.sampling_method or "")
    return not match or int(match.group(1)) == region.authority_id


@router.get("/regions/{authority_id}/batches")
def batches(authority_id: int, db: Session = Depends(get_db), op: Operator = Depends(assignment.manager)) -> list[dict]:
    region = get_region(db, authority_id)
    return [
        {"batch_key": batch.batch_key, "candidate_count": batch.candidate_count}
        for batch in db.scalars(same_region(region).order_by(Batch.created_at.desc()))
        if authority_matches(batch, region)
    ]


def target(db: Session, body: Selection, region: Region) -> Batch | None:
    if body.mode == "create":
        if db.scalar(select(Batch.id).where(Batch.batch_key == body.batch_key)):
            raise HTTPException(409, "名单名称已存在，请更名或选择追加到已有名单")
        return None
    batch = db.scalar(same_region(region).where(Batch.batch_key == body.batch_key))
    if not batch or not authority_matches(batch, region):
        raise HTTPException(409, "未找到该地区的目标名单，请重新选择")
    return batch


def inspect_selection(
    db: Session, body: Selection, op: Operator, batch: Batch | None, *, lock: bool = False
) -> tuple[dict, list[Entry]]:
    query = (
        select(Entry)
        .options(defer(Entry.raw))
        .where(*entry_filters(body.authority_id, body.business_type_id, body.view, body.q))
    )
    if body.fhrsids is not None:
        query = query.where(Entry.fhrsid.in_(body.fhrsids))
    entries = list(db.scalars(query.order_by(Entry.fhrsid).limit(MAX_ENTRIES + 1)))
    if len(entries) > MAX_ENTRIES:
        raise HTTPException(422, "一次最多加入 5000 家，请缩小筛选范围或勾选门店")
    if body.fhrsids is not None and len(entries) != len(body.fhrsids):
        raise HTTPException(409, "已勾选门店与当前地区或筛选范围不一致，请刷新后重新勾选")
    keys = [e.data["source_key"] for e in entries if e.present]
    query_leads = select(Lead.source_key, Lead.id, Lead.assigned_to).where(Lead.source_key.in_(keys)).order_by(Lead.id)
    if lock:
        query_leads = query_leads.with_for_update()
    known = {key: (identity, owner) for key, identity, owner in db.execute(query_leads)}
    already = (
        set(
            db.scalars(
                select(BatchLead.lead_id).where(
                    BatchLead.batch_id == batch.id, BatchLead.lead_id.in_([row[0] for row in known.values()])
                )
            )
        )
        if batch
        else set()
    )
    owner_counts: Counter[str] = Counter()
    new_members: list[Entry] = []
    snapshot = []
    created = skipped = 0
    for entry in entries:
        lead_id, owner = known.get(entry.data["source_key"], (None, None))
        snapshot.append(
            (entry.fhrsid, entry.last_seen_run_id, entry.fingerprint, entry.present, lead_id, owner, lead_id in already)
        )
        if not entry.present:
            skipped += 1
        elif lead_id not in already:
            new_members.append(entry)
            created += int(lead_id is None)
            if owner:
                owner_counts[owner] += 1
    # 签名绑定操作人、选项、具体名单和逐店状态。仅凭相同数量不能证明范围未变化。
    payload = ["directory.join.v1", op.id, body.model_dump(exclude={"token"}), batch.id if batch else None, snapshot]
    token = hmac.new(
        get_settings().secret_key.encode(), json.dumps(payload, default=str).encode(), "sha256"
    ).hexdigest()
    return {
        "token": token,
        "total": len(entries),
        "selected": len(new_members),
        "created": created,
        "linked": len(new_members) - created,
        "already_in_list": len(already),
        "existing_lead_ids": sorted(str(i) for i in already),
        "skipped": skipped,
        "skipped_reason": "本次未发现，保留历史记录" if skipped else None,
        "unassigned": len(new_members) - sum(owner_counts.values()),
        "owner_counts": dict(owner_counts),
    }, new_members


@router.post("/join/preview")
def preview(body: Selection, db: Session = Depends(get_db), op: Operator = Depends(assignment.manager)) -> dict:
    if body.assigned_to and not db.scalar(
        select(Operator.id).where(
            Operator.username == body.assigned_to, Operator.is_active.is_(True), Operator.role == "member"
        )
    ):
        raise HTTPException(422, "接收人必须为有效业务成员")
    region = get_region(db, body.authority_id)
    batch = target(db, body, region)
    result, _ = inspect_selection(db, body, op, batch)
    return result


def assign_new(db: Session, op: Operator, assigned_to: str, added: list[uuid.UUID], created: set[uuid.UUID]) -> None:
    # 全新主档无历史，批量写入初始归属。复用的未分配门店仍按原有交接规则检查在途任务。
    reason = "从门店池加入名单时分配未分配门店"
    if created:
        db.execute(update(Lead).where(Lead.id.in_(created)).values(assigned_to=assigned_to))
        for identity in created:
            audit.record(
                db,
                op,
                "lead_assigned",
                "lead",
                identity,
                before={"assigned_to": None},
                after={"assigned_to": assigned_to, "reason": reason},
            )
    for lead in db.scalars(select(Lead).where(Lead.id.in_(set(added) - created), Lead.assigned_to.is_(None))):
        assignment.transfer(db, lead, assigned_to, op, reason)


def check_other_lookups(db: Session, batch: Batch, reused: set[uuid.UUID]) -> None:
    if not reused:
        return
    other_ids = sorted(
        set(db.scalars(select(BatchLead.batch_id).where(BatchLead.lead_id.in_(reused), BatchLead.batch_id != batch.id)))
    )
    # 与单店完善及名单任务共用锁键。事务锁随本次加入一起释放，不额外占用每个名单一条连接。
    for identity in other_ids:
        key = int.from_bytes(identity.bytes[:8], "big", signed=True)
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}):
            raise HTTPException(409, "关联名单正在操作，请稍后重试或取消同时查找")
    active = db.scalars(
        select(workflows.Workflow).where(
            workflows.Workflow.batch_id.in_(other_ids), workflows.Workflow.status.in_(["pending", "running"])
        )
    )
    shared = {str(identity) for identity in reused}
    for task in active:
        if task.scope_ids is None or shared.intersection(task.scope_ids):
            raise HTTPException(409, "部分门店正在其他名单完善，请取消同时查找或稍后重试")


@router.post("/join")
def join(body: Confirmation, db: Session = Depends(get_db), op: Operator = Depends(assignment.manager)) -> dict:
    if body.assigned_to:
        assignment.lock_assignment(db, op, body.assigned_to)
    else:
        lock_current(db, op)
        assignment.manager(op)
    # 同步批次提交时会更新这个地区，确认期间保留同一版来源与同步时间。
    region = get_region(db, body.authority_id, lock=True)
    batch = target(db, body, region)
    if batch is None:
        identity = db.scalar(
            insert(Batch)
            .values(batch_key=body.batch_key, region=region.name, country="GB", source_name="fsa")
            .on_conflict_do_nothing(index_elements=[Batch.batch_key])
            .returning(Batch.id)
        )
        if not identity:
            raise HTTPException(409, "名单名称已存在，请更名或选择追加到已有名单")
        batch = db.get(Batch, identity)
        assert batch is not None
        audit.record(db, op, "create", "batch", batch.id, after={"batch_key": batch.batch_key, "region": region.name})
    with workflows.lock(db, batch):
        workflows.ensure_idle(db, batch)
        result, entries = inspect_selection(db, body, op, batch if body.mode == "append" else None, lock=True)
        if not hmac.compare_digest(result["token"], body.token):
            raise HTTPException(409, "门店、来源版本、名单或负责人已变化，请重新预览")
        if not entries:
            raise HTTPException(409, "没有可加入的门店，请重新预览或查看已有名单")
        types = sorted({e.business_type_id for e in entries})
        service.require_pool(db, region.authority_id, types)
        added, created = service.attach_entries(
            db,
            batch,
            region,
            types,
            entries,
            op.username,
            selection="勾选" if body.scope == "selected" else "按筛选范围",
        )
        if len(created) != result["created"]:
            raise HTTPException(409, "已有其他名单加入了同一门店，请重新预览")
        if body.lookup:
            check_other_lookups(db, batch, set(added) - created)
        if body.assigned_to:
            assign_new(db, op, body.assigned_to, added, created)
        workflow_id = None
        if body.lookup:
            # 加入与入队同事务，任何异常整笔回滚。任务只含本次新增成员，恢复后也不扩到整批。
            request = workflows.WorkflowIn(kind="enrich", phase="review", lead_ids=added)
            task = workflows.prepare(db, batch, request, op.username)
            task.steps = ["overture", *task.steps]
            task.params = {**task.params, "background": True, "source": "directory"}
            workflow_id = str(task.id)
            audit.record(
                db,
                op,
                "start_list_workflow",
                "list_workflow",
                task.id,
                after={"kind": task.kind, "params": task.params},
            )
        audit.record(
            db,
            op,
            "join_directory",
            "batch",
            batch.id,
            after={
                **body.model_dump(exclude={"token", "fhrsids"}),
                **{k: v for k, v in result.items() if k not in {"token", "existing_lead_ids"}},
                "workflow_id": workflow_id,
            },
        )
        db.commit()
        return {**result, "batch_key": body.batch_key, "workflow_id": workflow_id}
