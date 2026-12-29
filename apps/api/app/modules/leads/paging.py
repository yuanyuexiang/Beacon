"""按当前用户的门店范围筛选。只为当页组装详情，跨页操作使用轻量 ID。"""

import uuid
from typing import Literal

from fastapi import Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import Operator
from app.integrations.social_profiles import is_platform_link
from app.modules.leads.email_backfill import missing_email
from app.modules.leads.models import BatchLead, Lead, ScreeningClass
from app.modules.menus.models import FetchStatus, MenuAnalysis, MenuAsset
from app.modules.sales.activity import progress
from app.modules.sales.models import ChannelEligibility


class ListFilters:
    def __init__(
        self,
        paged: bool = False,
        q: str = Query(default="", max_length=256),
        owner_view: Literal["all", "mine", "unassigned", "returned"] = "all",
        owner: str | None = None,
        business_type: int | None = None,
        missing: Literal["website", "contacts", "email", "menu", "analysis", "failed"] | None = None,
        sort: Literal["name", "follow_up", "updated_at"] = "updated_at",
        descending: bool = True,
    ):
        self.paged = paged
        self.q = q.strip()
        self.owner_view = owner_view
        self.owner = owner
        self.business_type = business_type
        self.missing = missing
        self.sort = sort
        self.descending = descending


def page(
    db: Session,
    batch_id: uuid.UUID | None,
    screen: ScreeningClass | None,
    op: Operator,
    filters: ListFilters,
    offset: int,
    limit: int,
) -> tuple[list[Lead], dict]:
    base = select(Lead).order_by(None)
    if batch_id:
        base = base.join(BatchLead).where(BatchLead.batch_id == batch_id)
    stats = db.execute(
        base.with_only_columns(
            func.count(Lead.id),
            func.count(Lead.id).filter(func.trim(Lead.website) != ""),
            func.count(Lead.id).filter(Lead.screening_class == ScreeningClass.candidate),
            func.count(Lead.id).filter(Lead.screening_class == ScreeningClass.unchecked),
            func.array_agg(Lead.assigned_to.distinct()),
            func.array_agg(Lead.id),
        )
    ).one()
    query = base.with_only_columns(Lead.id)
    if filters.owner_view == "mine":
        query = query.where(Lead.assigned_to == op.username)
    elif filters.owner_view in ("unassigned", "returned"):
        query = query.where(Lead.assigned_to.is_(None))
        if filters.owner_view == "returned":
            query = query.where(Lead.raw["assignment_return"].astext.is_not(None))
    if filters.owner:
        query = query.where(Lead.assigned_to == filters.owner)
    if screen:
        query = query.where(Lead.screening_class == screen)
    if filters.business_type:
        query = query.where(Lead.raw["BusinessTypeID"].astext == str(filters.business_type))
    if filters.q:
        query = query.where(
            Lead.name.icontains(filters.q, autoescape=True) | Lead.postcode.icontains(filters.q, autoescape=True)
        )
    contact = select(ChannelEligibility.lead_id).where(ChannelEligibility.lead_id == Lead.id)
    assets = select(MenuAsset.id).where(MenuAsset.lead_id == Lead.id)
    fetched = assets.where(MenuAsset.fetch_status == FetchStatus.fetched)
    latest = (
        select(func.max(MenuAnalysis.version))
        .where(MenuAnalysis.asset_id == MenuAsset.id)
        .correlate(MenuAsset)
        .scalar_subquery()
    )
    current = select(MenuAnalysis.id).where(
        MenuAnalysis.asset_id == MenuAsset.id,
        MenuAnalysis.version == latest,
        MenuAnalysis.input_sha256 == MenuAsset.sha256,
    )
    if filters.missing == "website":
        query = query.where(func.coalesce(func.trim(Lead.website), "") == "")
    if filters.missing == "email":
        query = query.where(missing_email())
    if filters.missing == "menu":
        query = query.where(~fetched.exists())
    if filters.missing == "analysis":
        query = query.where(
            fetched.where(~current.where(MenuAnalysis.status.in_(["succeeded", "needs_review"])).exists()).exists()
        )
    if filters.missing == "failed":
        query = query.where(
            assets.where(MenuAsset.fetch_status == FetchStatus.failed).exists()
            | fetched.where(current.where(MenuAnalysis.status == "failed").exists()).exists()
            | (Lead.raw["contacts_scan"]["pages_failed"].astext.regexp_match("^[1-9]"))
        )
    order = func.lower(Lead.name)
    if filters.sort == "updated_at":
        last_contact = contact.with_only_columns(func.max(ChannelEligibility.updated_at)).scalar_subquery()
        last_asset = assets.with_only_columns(func.max(MenuAsset.updated_at)).scalar_subquery()
        last_analysis = assets.join(MenuAnalysis).with_only_columns(func.max(MenuAnalysis.updated_at)).scalar_subquery()
        order = func.greatest(Lead.updated_at, last_contact, last_asset, last_analysis)
    ids = list(db.scalars(query.order_by(order.desc() if filters.descending else order.asc(), Lead.id)))
    has_contact: set[uuid.UUID] = set()
    if ids and (filters.missing == "contacts" or filters.sort == "follow_up"):
        # 只判断是否存在，重复主页不影响结果。先按条件批量筛选，再分页。
        rows = db.execute(
            select(ChannelEligibility.lead_id, ChannelEligibility.channel, ChannelEligibility.contact_ref).where(
                ChannelEligibility.lead_id.in_(query)
            )
        )
        has_contact = {lead_id for lead_id, channel, value in rows if not is_platform_link(channel.value, value or "")}
        if filters.missing == "contacts":
            ids = [lead_id for lead_id in ids if lead_id not in has_contact]
    if filters.sort == "follow_up" and ids:
        states = progress(db, ids)
        reviewed = set(
            db.scalars(
                query.where(fetched.where(current.where(MenuAnalysis.review_state == "reviewed").exists()).exists())
            )
        )

        def priority(key: uuid.UUID) -> int:
            rank = {
                "send_unknown": 0,
                "phone_action": 1,
                "send_failed": 1,
                "awaiting_send": 1,
                "queued": 6,
                "sending": 6,
                "waiting_acceptance": 6,
                "completed": 6,
                "suppressed": 9,
                "replied": 0,
                "pending": 1,
                "paused": 2,
                "waiting_reply": 6,
            }
            return rank.get(states[key]["status"], 5 if key not in has_contact else 3 if key in reviewed else 4)

        ids.sort(key=priority, reverse=filters.descending)
    size = max(1, min(500, limit))
    start = min(max(0, offset), max(0, (len(ids) - 1) // size * size))
    selected = ids[start : start + size]
    by_id = {row.id: row for row in db.scalars(select(Lead).where(Lead.id.in_(selected)))}
    return [by_id[i] for i in selected if i in by_id], {
        "stats": dict(zip(("total", "website", "candidate", "unchecked"), stats[:4], strict=True)),
        "owners": sorted(o for o in stats[4] or [] if o),
        "all_ids": stats[5] or [],
        "matching_ids": ids,
        "offset": start,
    }
