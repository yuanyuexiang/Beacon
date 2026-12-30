"""按历史 Overture 匹配 ID 从本地缓存补邮箱，不下载、不重新匹配、不提交事务。"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from uuid import UUID

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations import overture
from app.modules.leads.models import BatchLead, Lead


def _missing_place(lead: Lead) -> str | None:
    ov = (lead.raw or {}).get("overture")
    # 新版已读取邮箱但没有结果时会明确保存 []，不再用旧快照覆盖。
    if not isinstance(ov, dict) or ov.get("matched") is not True or ov.get("emails") is not None:
        return None
    key = ov.get("place_id")
    return key if isinstance(key, str) and key.strip() else None


def _bbox(value: object) -> overture.BBox | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if not all(type(n) in (int, float) and -181 < n < 181 for n in value):
        return None
    return value[0], value[1], value[2], value[3]


def cached_emails(db: Session, leads: Sequence[Lead]) -> dict[str, list[str]]:
    """一次读取一组门店。仅需 Lead.id、raw.overture，返回 place_id 到有效邮箱的映射。"""
    from app.modules.leads.workflows import Workflow

    missing = {lead.id: key for lead in leads if (key := _missing_place(lead))}
    if not missing:
        return {}
    members = select(BatchLead.batch_id, BatchLead.lead_id).where(BatchLead.lead_id.in_(missing.keys()))
    by_batch: dict[UUID, set[str]] = defaultdict(set)
    for batch_id, lead_id in db.execute(members):
        by_batch[batch_id].add(missing[lead_id])
    if not by_batch:
        return {}

    data_dir = get_settings().data_dir
    files: dict[Path, set[UUID]] = defaultdict(set)
    # 同一名单多次追加或只查部分成员时，每次范围都可能不同。仅取边界，不取完整任务内容。
    boxes = func.jsonb_path_query_array(Workflow.results, cast("$[*].bbox", JSONPATH), type_=JSONB)
    history = (
        select(Workflow.batch_id, boxes)
        .where(Workflow.batch_id.in_(by_batch.keys()))
        .order_by(Workflow.created_at.desc(), Workflow.id.desc())
    )
    for batch_id, values in db.execute(history):
        for value in values:
            if bbox := _bbox(value):
                files[overture.cache_path(bbox, data_dir)].add(batch_id)

    # 独立的整批同步没有工作流记录，按 service.batch_bbox 的默认边距还原缓存路径。
    bounds = (
        select(BatchLead.batch_id, func.min(Lead.lng), func.min(Lead.lat), func.max(Lead.lng), func.max(Lead.lat))
        .join(Lead, Lead.id == BatchLead.lead_id)
        .where(BatchLead.batch_id.in_(by_batch.keys()), Lead.lng.is_not(None), Lead.lat.is_not(None))
        .group_by(BatchLead.batch_id)
    )
    for batch_id, *coords in db.execute(bounds):
        if not (bbox := _bbox(coords)):
            continue
        west, south, east, north = bbox
        extent = (west - 0.01, south - 0.01, east + 0.01, north + 0.01)
        files[overture.cache_path(extent, data_dir)].add(batch_id)

    found: dict[str, list[str]] = {}
    for path, batches in files.items():
        wanted = {key for batch_id in batches for key in by_batch[batch_id] if key not in found}
        if wanted:
            found.update(overture.read_cached_emails(path, wanted))
    return found


def apply_cached_emails(lead: Lead, emails_by_place: Mapping[str, list[str]]) -> bool:
    """写回前检查当前匹配和邮箱状态，只替换 JSON 中缺少的邮箱字段。"""
    key = _missing_place(lead)
    if not key or not (emails := emails_by_place.get(key)):
        return False
    raw = lead.raw or {}
    lead.raw = {**raw, "overture": {**raw["overture"], "emails": emails}}
    return True
