"""按当前用户的门店范围筛选。只为当页组装详情，跨页操作使用轻量 ID。"""

import uuid
from dataclasses import dataclass
from typing import Literal

from fastapi import Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import Operator
from app.modules.leads import contact_index
from app.modules.leads.models import BatchLead, Lead, ScreeningClass
from app.modules.menus.models import FetchStatus, MenuAnalysis, MenuAsset
from app.modules.sales.activity import progress
from app.modules.sales.models import Channel, ChannelEligibility


class ListFilters:
    def __init__(
        self,
        paged: bool = False,
        q: str = Query(default="", max_length=256),
        owner_view: Literal["all", "mine", "unassigned", "returned"] = "all",
        owner: str | None = None,
        business_type: int | None = None,
        missing: Literal["website", "contacts", "email", "menu", "analysis", "failed"] | None = None,
        contact_state: Literal[
            "recorded",
            "selectable",
            "pending",
            "found",
            "unsearched",
            "empty",
            "no_source",
            "skipped",
            "partial",
            "failed",
            "unknown",
        ]
        | None = None,
        channel: Channel | Literal["social"] | None = None,
        channel_missing: bool = False,
        touch_channel: Channel | None = None,
        untouched_channel: Channel | None = None,
        touch_state: Literal["untouched", "contacted", "multiple", "unanswered", "overdue", "replied"] | None = None,
        follow_up: Literal[
            "uncontacted",
            "needs_attention",
            "not_started",
            "preparing",
            "recorded",
            "pending",
            "paused",
            "replied",
            "waiting_reply",
            "follow_due",
            "completed",
            "suppressed",
            "queued",
            "sending",
            "send_unknown",
            "send_failed",
            "phone_action",
            "awaiting_send",
            "waiting_acceptance",
        ]
        | None = None,
        sort: Literal["name", "follow_up", "updated_at"] = "updated_at",
        descending: bool = True,
    ):
        self.paged = paged
        self.q = q.strip()
        self.owner_view = owner_view
        self.owner = owner
        self.business_type = business_type
        self.missing = missing
        self.contact_state = contact_state
        self.channel = channel
        self.channel_missing = channel_missing
        self.touch_channel = touch_channel
        self.untouched_channel = untouched_channel
        self.touch_state = touch_state
        self.follow_up = follow_up
        self.sort = sort
        self.descending = descending

    @property
    def has_progress_filters(self) -> bool:
        return bool(self.follow_up or self.touch_channel or self.untouched_channel or self.touch_state)

    def matches_progress(self, state: dict) -> bool:
        # 渠道历史与当前是否有此联系方式相互独立，结果不明不能当成该渠道未发。
        channels = state["touched_channels"]
        unknown = state["unknown_channels"]
        if self.touch_channel and self.touch_channel not in channels:
            return False
        if self.untouched_channel and (self.untouched_channel in channels or self.untouched_channel in unknown):
            return False
        if self.touch_state == "untouched" and (channels or unknown or state["last_contact_at"]):
            return False
        if self.touch_state == "contacted" and not channels:
            return False
        if self.touch_state == "multiple" and len(channels) < 2:
            return False
        if self.touch_state == "unanswered" and state["unanswered_days"] is None:
            return False
        if self.touch_state == "overdue" and not state["unanswered_over_3d"]:
            return False
        if self.touch_state == "replied" and state["last_reply_at"] is None:
            return False
        if self.follow_up == "uncontacted":
            return not state["last_contact_at"] and state["status"] in {"not_started", "preparing", "recorded"}
        if self.follow_up == "needs_attention":
            return state["status"] in {
                "send_unknown",
                "send_failed",
                "replied",
                "pending",
                "phone_action",
                "awaiting_send",
                "paused",
                "follow_due",
            }
        return self.follow_up is None or state["status"] == self.follow_up


@dataclass
class SalesPage:
    leads: list[Lead]
    metadata: dict
    contacts: dict[uuid.UUID, contact_index.ContactInfo]
    states: dict[uuid.UUID, dict]


def page(
    db: Session,
    batch_id: uuid.UUID | None,
    screen: ScreeningClass | None,
    op: Operator,
    filters: ListFilters,
    offset: int,
    limit: int,
    selection: list[uuid.UUID] | None = None,
) -> SalesPage:
    base = select(Lead).order_by(None)
    if batch_id:
        base = base.join(BatchLead).where(BatchLead.batch_id == batch_id)
    if selection is not None:
        base = base.where(Lead.id.in_(selection))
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
    ordered = query.order_by(order.desc() if filters.descending else order.asc(), Lead.id)
    rows = db.execute(ordered.add_columns(Lead.name, Lead.postcode)).all()
    info = contact_index.index(db, [row.id for row in rows])
    term = filters.q.casefold()
    ids = [
        row.id
        for row in rows
        if (
            not term
            or term in row.name.casefold()
            or term in (row.postcode or "").casefold()
            or info[row.id].contains(term)
        )
        and (filters.missing != "contacts" or not info[row.id].rows)
        and (filters.missing != "email" or not info[row.id].has_channel("email"))
        and (not filters.channel or info[row.id].has_channel(filters.channel) != filters.channel_missing)
    ]
    states = progress(db, ids) if filters.sort == "follow_up" or filters.has_progress_filters else {}
    if filters.has_progress_filters:
        ids = [i for i in ids if filters.matches_progress(states[i])]
    # 快捷统计受其他筛选约束，切换状态时分母保持稳定，不只统计当前页。
    contact_stats = {"total": len(ids)}
    for key in ("recorded", "selectable", "pending"):
        contact_stats[key] = sum(info[i].matches(key) for i in ids)
    if filters.contact_state:
        ids = [i for i in ids if info[i].matches(filters.contact_state)]
    if filters.sort == "follow_up" and ids:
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
                "follow_due": 2,
                "paused": 2,
                "waiting_reply": 6,
            }
            return rank.get(states[key]["status"], 5 if not info[key].rows else 3 if key in reviewed else 4)

        ids.sort(key=priority, reverse=filters.descending)
    size = max(1, min(500, limit))
    start = max(0, offset)
    if filters.paged or selection is not None:
        start = min(start, max(0, (len(ids) - 1) // size * size))
    selected = ids[start : start + size]
    by_id = {row.id: row for row in db.scalars(select(Lead).where(Lead.id.in_(selected)))}
    return SalesPage(
        leads=[by_id[i] for i in selected if i in by_id],
        metadata={
            "touch_filters_supported": True,
            "contact_stats": contact_stats,
            "stats": dict(zip(("total", "website", "candidate", "unchecked"), stats[:4], strict=True)),
            "owners": sorted(o for o in stats[4] or [] if o),
            "all_ids": stats[5] or [],
            "matching_ids": ids,
            "offset": start,
        },
        contacts={i: info[i] for i in by_id},
        states={i: states[i] for i in by_id} if states else progress(db, list(by_id)),
    )
